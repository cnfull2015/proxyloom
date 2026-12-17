"""Command-line interface for ProxyLoom."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import signal
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

from ._version import __version__
from .ca import CertificateAuthority, MitmUnavailableError
from .client import ProxyClient, serialize_flows
from .config import (
    DEFAULT_MAX_BODY_BYTES,
    DEFAULT_MAX_FLOWS,
    DEFAULT_MAX_MESSAGE_BYTES,
    DEFAULT_PROXY_HOST,
    DEFAULT_PROXY_PORT,
    DEFAULT_TIMEOUT,
    Settings,
    resolve_home,
)
from .daemon import start_daemon, stop_daemon
from .errors import (
    DaemonError,
    FlowWaitTimeout,
    ProxyAPIError,
    ProxyLoomError,
    ProxyNotRunningError,
)
from .models import Flow
from .server import ProxyServer
from .util import format_size

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_NOT_RUNNING = 3
EXIT_TIMEOUT = 124


class CliError(Exception):
    """An expected CLI error with a chosen process exit code."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _add_common(parser: argparse.ArgumentParser) -> None:
    # SUPPRESS lets options work both before and after the subcommand without a
    # leaf parser's default overwriting a value parsed by its parent.
    parser.add_argument(
        "--home",
        default=argparse.SUPPRESS,
        help="state directory (default: PROXYLOOM_HOME or ~/.proxyloom)",
    )
    parser.add_argument(
        "--json",
        dest="json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="emit machine-readable JSON",
    )


def _add_server_options(parser: argparse.ArgumentParser, include_wait: bool = False) -> None:
    parser.add_argument("--host", default=DEFAULT_PROXY_HOST, help="proxy listen host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PROXY_PORT, help="proxy listen port; 0 picks a free port")
    parser.add_argument(
        "--control-port",
        type=int,
        default=None,
        help="loopback control API port (default: proxy port + 1; 0 picks a free port)",
    )
    parser.add_argument("--https", action="store_true", help="enable opt-in HTTPS interception with a local CA")
    parser.add_argument("--upstream-ca", default=None, help="extra CA bundle used to verify upstream TLS")
    parser.add_argument(
        "--insecure-upstream",
        action="store_true",
        help="do not verify TLS certificates of upstream HTTPS servers (testing only)",
    )
    parser.add_argument("--max-body-bytes", type=int, default=DEFAULT_MAX_BODY_BYTES, help="stored body bytes per direction")
    parser.add_argument(
        "--max-message-bytes", type=int, default=DEFAULT_MAX_MESSAGE_BYTES, help="maximum buffered request/response body"
    )
    parser.add_argument("--max-flows", type=int, default=DEFAULT_MAX_FLOWS, help="maximum flows kept in memory")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="upstream and client socket timeout in seconds")
    parser.add_argument(
        "--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], help="log verbosity"
    )
    if include_wait:
        parser.add_argument("--wait", type=float, default=10.0, help="seconds to wait for daemon readiness")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="proxyloom",
        description="Agent-native local HTTP/HTTPS debugging proxy with SDK, Skills, and CLI.",
    )
    _add_common(parser)
    parser.add_argument("--version", action="version", version=f"proxyloom {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    version_parser = subparsers.add_parser("version", help="show the ProxyLoom version")
    _add_common(version_parser)
    version_parser.set_defaults(handler=_cmd_version)

    run_parser = subparsers.add_parser("run", help="run the proxy in the foreground")
    _add_common(run_parser)
    _add_server_options(run_parser)
    run_parser.set_defaults(handler=_cmd_run)

    start_parser = subparsers.add_parser("start", help="start a detached background proxy")
    _add_common(start_parser)
    _add_server_options(start_parser, include_wait=True)
    start_parser.set_defaults(handler=_cmd_start)

    status_parser = subparsers.add_parser("status", help="show background proxy status")
    _add_common(status_parser)
    status_parser.set_defaults(handler=_cmd_status)

    stop_parser = subparsers.add_parser("stop", help="stop the background proxy")
    _add_common(stop_parser)
    stop_parser.add_argument("--timeout", type=float, default=5.0, help="seconds to wait for shutdown")
    stop_parser.set_defaults(handler=_cmd_stop)

    flows_parser = subparsers.add_parser("flows", help="query, inspect, export, or clear captured flows")
    _add_common(flows_parser)
    flows_sub = flows_parser.add_subparsers(dest="flows_command", metavar="ACTION", required=True)

    list_parser = flows_sub.add_parser("list", help="list recent flows (newest first)")
    _add_common(list_parser)
    _add_flow_filter_options(list_parser, include_limit=True)
    list_parser.set_defaults(handler=_cmd_flows_list)

    get_parser = flows_sub.add_parser("get", help="show one complete flow")
    _add_common(get_parser)
    get_parser.add_argument("flow_id", help="flow id such as f_000001")
    get_parser.set_defaults(handler=_cmd_flows_get)

    clear_parser = flows_sub.add_parser("clear", help="clear in-memory and on-disk captured flows")
    _add_common(clear_parser)
    clear_parser.set_defaults(handler=_cmd_flows_clear)

    export_parser = flows_sub.add_parser("export", help="export full flows as JSON, NDJSON, or HAR")
    _add_common(export_parser)
    export_parser.add_argument("file", nargs="?", default=None, help="output file; omit or use - for stdout")
    export_parser.add_argument("--format", choices=["json", "ndjson", "har"], default="json", help="export format")
    export_parser.add_argument("--kind", choices=["http", "tunnel"], default=None, help="only one flow kind")
    export_parser.add_argument("--limit", type=int, default=5000, help="maximum number of flows")
    export_parser.set_defaults(handler=_cmd_flows_export)

    replay_parser = subparsers.add_parser("replay", help="re-send a captured HTTP request upstream")
    _add_common(replay_parser)
    replay_parser.add_argument("flow_id", help="captured HTTP flow id to replay")
    replay_parser.add_argument("--header", action="append", default=[], metavar="NAME:VALUE", help="override/add a request header")
    replay_parser.add_argument("--remove-header", action="append", default=[], metavar="NAME", help="remove a request header")
    body_group = replay_parser.add_mutually_exclusive_group()
    body_group.add_argument("--body", default=None, help="replace the request body with UTF-8 text")
    body_group.add_argument("--body-file", default=None, help="replace the request body with bytes from a file")
    body_group.add_argument("--body-base64", default=None, help="replace the request body with base64-decoded bytes")
    replay_parser.add_argument("--timeout", type=float, default=None, help="upstream timeout in seconds")
    replay_parser.set_defaults(handler=_cmd_replay)

    wait_parser = subparsers.add_parser("wait", help="wait until a matching flow is captured")
    _add_common(wait_parser)
    _add_flow_filter_options(wait_parser, include_limit=False)
    wait_parser.add_argument("--timeout", type=float, default=10.0, help="maximum wait in seconds")
    wait_parser.add_argument("--after-id", default=None, help="ignore flows at or before this id")
    wait_parser.set_defaults(handler=_cmd_wait)

    ca_parser = subparsers.add_parser("ca", help="manage the local HTTPS interception CA")
    _add_common(ca_parser)
    ca_sub = ca_parser.add_subparsers(dest="ca_command", metavar="ACTION", required=True)
    ca_show_parser = ca_sub.add_parser("show", help="show CA paths and fingerprint")
    _add_common(ca_show_parser)
    ca_show_parser.set_defaults(handler=_cmd_ca_show)
    ca_init_parser = ca_sub.add_parser("init", help="create the local CA if needed")
    _add_common(ca_init_parser)
    ca_init_parser.set_defaults(handler=_cmd_ca_init)
    return parser


def _add_flow_filter_options(parser: argparse.ArgumentParser, include_limit: bool) -> None:
    parser.add_argument("--kind", choices=["http", "tunnel"], default=None, help="filter by flow kind")
    parser.add_argument("--method", default=None, help="filter by HTTP method")
    parser.add_argument("--host", default=None, help="filter by host (shell wildcards such as *.example.com accepted)")
    parser.add_argument("--status", type=int, default=None, help="filter by HTTP status code")
    parser.add_argument("--path", default=None, help="case-insensitive path substring filter")
    parser.add_argument("--search", default=None, help="case-insensitive URL/header/body text search")
    if include_limit:
        parser.add_argument("--limit", type=int, default=20, help="maximum flows to list (default: 20, newest first)")


def _home(args: argparse.Namespace) -> Path:
    return resolve_home(getattr(args, "home", None))


def _json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False))


def _emit_json(payload: Any, *, stream: Any = None) -> None:
    target = stream or sys.stdout
    target.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    target.flush()


def _print(message: str = "") -> None:
    print(message, flush=True)


def _settings_from_args(args: argparse.Namespace) -> Settings:
    control_port = args.control_port
    if control_port is None:
        control_port = args.port + 1 if args.port > 0 else 0
    settings = Settings(
        home=_home(args),
        proxy_host=args.host,
        proxy_port=args.port,
        control_port=control_port,
        https=args.https,
        upstream_ca_file=Path(args.upstream_ca) if args.upstream_ca else None,
        upstream_verify=not args.insecure_upstream,
        max_body_bytes=args.max_body_bytes,
        max_message_bytes=args.max_message_bytes,
        max_flows=args.max_flows,
        timeout=args.timeout,
        log_level=args.log_level,
    )
    settings.validate()
    return settings


def _public_state(state: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in state.items() if key != "control_token"}


# ----------------------------------------------------------------------
# Basic commands
# ----------------------------------------------------------------------
def _cmd_version(args: argparse.Namespace) -> int:
    if _json(args):
        _emit_json({"name": "proxyloom", "version": __version__})
    else:
        _print(f"proxyloom {__version__}")
    return EXIT_OK


def _cmd_run(args: argparse.Namespace) -> int:
    settings = _settings_from_args(args)
    logging.basicConfig(
        level=getattr(logging, settings.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
    )
    server = ProxyServer(settings)

    async def runner() -> None:
        await server.start()
        loop = asyncio.get_running_loop()

        def request_stop(*_ignored: Any) -> None:
            loop.call_soon_threadsafe(server.request_shutdown)

        previous_handlers: dict[int, Any] = {}
        for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
            if sig is None:
                continue
            try:
                previous_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, request_stop)
            except (ValueError, OSError):
                pass
        ready = server.status_dict()
        if _json(args):
            _emit_json({"ready": True, **ready})
        else:
            _print(f"ProxyLoom {__version__} is listening")
            _print(f"  Proxy URL : {server.proxy_url}")
            _print(f"  Control   : {server.control_url}")
            _print(f"  State dir : {settings.home}")
            if settings.https:
                assert server.engine is not None and server.engine.ca is not None
                _print(f"  HTTPS MITM: enabled (CA: {server.engine.ca.cert_path})")
            else:
                _print("  HTTPS     : CONNECT tunnel (metadata only; enable --https for body capture)")
            _print("Press Ctrl+C to stop.")
        try:
            await server.serve_forever()
        finally:
            await server.stop()
            for sig, handler in previous_handlers.items():
                try:
                    signal.signal(sig, handler)
                except (ValueError, OSError):
                    pass

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        return EXIT_OK
    return EXIT_OK


def _cmd_start(args: argparse.Namespace) -> int:
    settings = _settings_from_args(args)
    if args.wait <= 0:
        raise CliError("--wait must be positive")
    state = start_daemon(settings, wait=args.wait)
    public = _public_state(state)
    if _json(args):
        _emit_json(public)
    else:
        _print(f"ProxyLoom {__version__} started (pid {state.get('pid')})")
        _print(f"  Proxy URL : {state.get('proxy_url')}")
        _print(f"  Control   : {state.get('control_url')}")
        _print(f"  State dir : {settings.home}")
        if settings.https:
            _print(f"  HTTPS MITM: enabled (CA: {state.get('ca_cert')})")
        else:
            _print("  HTTPS     : CONNECT tunnel only; restart with --https to capture HTTPS bodies")
    return EXIT_OK


def _cmd_status(args: argparse.Namespace) -> int:
    home = _home(args)
    client = ProxyClient(home)
    try:
        status = client.status()
    except ProxyNotRunningError:
        if _json(args):
            _emit_json({"running": False, "home": str(home)})
        else:
            _print(f"ProxyLoom is not running (state directory: {home}).")
        return EXIT_NOT_RUNNING
    if _json(args):
        _emit_json(status)
    else:
        stats = status.get("stats", {})
        https = status.get("https", {})
        _print(f"ProxyLoom {status.get('version')} is running (pid {status.get('pid')})")
        _print(f"  Proxy URL : {status['proxy']['url']}")
        _print(f"  Control   : {status['control']['url']}")
        _print(f"  State dir : {status.get('home')}")
        _print(f"  Started   : {status.get('started_at')} (uptime {status.get('uptime_ms', 0) / 1000:.1f}s)")
        _print(f"  HTTPS MITM: {'enabled' if https.get('enabled') else 'disabled (CONNECT tunnel)'}")
        if https.get("enabled") and https.get("ca_cert"):
            _print(f"  CA cert   : {https['ca_cert']}")
        _print(
            "  Flows     : "
            f"{stats.get('in_memory', 0)} in memory, {stats.get('captured_total', 0)} captured, "
            f"{stats.get('dropped', 0)} dropped ({stats.get('by_kind', {})})"
        )
    return EXIT_OK


def _cmd_stop(args: argparse.Namespace) -> int:
    if args.timeout <= 0:
        raise CliError("--timeout must be positive")
    result = stop_daemon(Settings(home=_home(args)), timeout=args.timeout)
    if _json(args):
        _emit_json(result)
    elif result.get("stopped"):
        _print(f"ProxyLoom stopped (pid {result.get('pid')}).")
    else:
        _print("ProxyLoom is not running.")
    return EXIT_OK


# ----------------------------------------------------------------------
# Flow commands
# ----------------------------------------------------------------------
def _client(args: argparse.Namespace) -> ProxyClient:
    return ProxyClient(_home(args))


def _flow_filters(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "kind": getattr(args, "kind", None),
        "method": getattr(args, "method", None),
        "host": getattr(args, "host", None),
        "status": getattr(args, "status", None),
        "path": getattr(args, "path", None),
        "search": getattr(args, "search", None),
    }


def _cmd_flows_list(args: argparse.Namespace) -> int:
    if not 1 <= args.limit <= 5000:
        raise CliError("--limit must be between 1 and 5000", EXIT_USAGE)
    filters = _flow_filters(args)
    filters["limit"] = args.limit
    rows = _client(args).summaries(**filters)
    if _json(args):
        _emit_json(rows)
        return EXIT_OK
    if not rows:
        _print("No flows captured.")
        return EXIT_OK
    _print(f"{'ID':<9} {'KIND':<7} {'STATUS':<6} {'METHOD':<8} {'MS':>8} {'SIZE':>10}  URL")
    for row in rows:
        status = "ERR" if row.get("status") is None else str(row.get("status"))
        if row.get("kind") == "tunnel":
            body_size = "tunnel"
        else:
            body_size = format_size(int(row.get("response_body_size", 0) or 0))
        url = str(row.get("url", ""))
        if len(url) > 110:
            url = url[:107] + "..."
        if row.get("replay_of"):
            url += f"  (replay of {row['replay_of']})"
        if row.get("error"):
            url += f"  [error: {row['error']}]"
        _print(
            f"{row.get('id', ''):<9} {row.get('kind', ''):<7} {status:<6} {row.get('method', ''):<8} "
            f"{float(row.get('duration_ms', 0.0)):>8.1f} {body_size:>10}  {url}"
        )
    return EXIT_OK


def _cmd_flows_get(args: argparse.Namespace) -> int:
    flow = _client(args).get(args.flow_id)
    if _json(args):
        _emit_json(flow.to_dict())
    else:
        _print_flow(flow)
    return EXIT_OK


def _cmd_flows_clear(args: argparse.Namespace) -> int:
    cleared = _client(args).clear()
    if _json(args):
        _emit_json({"cleared": cleared})
    else:
        _print(f"Cleared {cleared} flow(s).")
    return EXIT_OK


def _cmd_flows_export(args: argparse.Namespace) -> int:
    if not 1 <= args.limit <= 5000:
        raise CliError("--limit must be between 1 and 5000", EXIT_USAGE)
    client = _client(args)
    target = args.file
    if target is None or target == "-":
        flows = client.flows(limit=args.limit, kind=args.kind)
        sys.stdout.write(serialize_flows(flows, args.format))
        sys.stdout.flush()
        return EXIT_OK
    count = client.export(target, format=args.format, limit=args.limit, kind=args.kind)
    if _json(args):
        _emit_json({"path": str(Path(target).expanduser().resolve()), "format": args.format, "flows": count})
    else:
        _print(f"Exported {count} flow(s) to {Path(target).expanduser().resolve()} as {args.format}.")
    return EXIT_OK


def _cmd_replay(args: argparse.Namespace) -> int:
    headers: dict[str, Optional[str]] = {}
    for spec in args.header:
        if ":" not in spec:
            raise CliError(f"--header must use NAME:VALUE syntax: {spec!r}", EXIT_USAGE)
        name, value = spec.split(":", 1)
        if not name.strip():
            raise CliError("--header name must not be empty", EXIT_USAGE)
        headers[name.strip()] = value.strip()
    for name in args.remove_header:
        if not name.strip():
            raise CliError("--remove-header name must not be empty", EXIT_USAGE)
        headers[name.strip()] = None
    body: Optional[bytes] = None
    if args.body is not None:
        body = args.body.encode("utf-8")
    elif args.body_file is not None:
        try:
            body = Path(args.body_file).read_bytes()
        except OSError as exc:
            raise CliError(f"could not read --body-file: {exc}") from exc
    elif args.body_base64 is not None:
        try:
            body = base64.b64decode(args.body_base64.encode("ascii"), validate=True)
        except Exception as exc:  # base64 raises binascii.Error
            raise CliError(f"--body-base64 is not valid base64: {exc}", EXIT_USAGE) from exc
    flow = _client(args).replay(
        args.flow_id, headers=headers or None, body=body, timeout=args.timeout
    )
    if _json(args):
        _emit_json(flow.to_dict())
    else:
        _print_replay_result(flow)
    return EXIT_OK


def _print_replay_result(flow: Flow) -> None:
    status = flow.status if flow.status is not None else "ERROR"
    target = f"{flow.method} {flow.url}"
    if flow.error:
        _print(f"Replay {flow.id} (of {flow.replay_of}) failed: {flow.error}")
    else:
        _print(f"Replay {flow.id} (of {flow.replay_of}) -> {status} {target} ({flow.duration_ms:.1f} ms)")
    _print(f"Inspect it with: proxyloom flows get {flow.id} --json")


def _cmd_wait(args: argparse.Namespace) -> int:
    if args.timeout <= 0:
        raise CliError("--timeout must be positive", EXIT_USAGE)
    client = _client(args)
    try:
        flow = client.wait_for(
            timeout=args.timeout,
            after_id=args.after_id,
            **_flow_filters(args),
        )
    except FlowWaitTimeout as exc:
        if _json(args):
            _emit_json(
                {"error": {"code": "timeout", "message": str(exc)}},
                stream=sys.stderr,
            )
        else:
            print(f"Timed out waiting for a matching flow after {args.timeout:g}s.", file=sys.stderr)
        return EXIT_TIMEOUT
    if _json(args):
        _emit_json(flow.to_dict())
    else:
        status = flow.status if flow.status is not None else "ERR"
        _print(f"{flow.id} {status} {flow.method} {flow.url} ({flow.duration_ms:.1f} ms)")
        _print(f"Inspect it with: proxyloom flows get {flow.id} --json")
    return EXIT_OK


# ----------------------------------------------------------------------
# CA commands
# ----------------------------------------------------------------------
def _cmd_ca_show(args: argparse.Namespace) -> int:
    ca = CertificateAuthority(_home(args))
    info = ca.info()
    if _json(args):
        _emit_json(info)
    elif not info["exists"]:
        _print(f"No ProxyLoom CA exists yet at {info['cert_path']}.")
        _print("Create it with: proxyloom ca init")
    else:
        _print(f"CA certificate: {info['cert_path']}")
        _print(f"CA private key: {info['key_path']}")
        _print(f"SHA-256 fingerprint: {info['fingerprint_sha256']}")
        _print("Trust this certificate only in environments where you intend to inspect HTTPS traffic.")
    return EXIT_OK


def _cmd_ca_init(args: argparse.Namespace) -> int:
    ca = CertificateAuthority(_home(args))
    try:
        ca.ensure()
    except MitmUnavailableError as exc:
        raise CliError(str(exc), EXIT_ERROR) from exc
    info = ca.info()
    if _json(args):
        _emit_json(info)
    else:
        _print(f"ProxyLoom CA is ready: {info['cert_path']}")
        _print(f"SHA-256 fingerprint: {info['fingerprint_sha256']}")
        _print("Trust this certificate only for local debugging, then remove it from trust stores when done.")
    return EXIT_OK


# ----------------------------------------------------------------------
# Human-readable flow rendering
# ----------------------------------------------------------------------
def _print_flow(flow: Flow) -> None:
    _print(f"Flow {flow.id} [{flow.kind}] {flow.method} {flow.url}")
    status = flow.status if flow.status is not None else "ERROR"
    _print(
        f"  status={status}  duration={flow.duration_ms:.1f} ms  source={flow.source}  "
        f"mitm={'yes' if flow.mitm else 'no'}  replay_of={flow.replay_of or '-'}"
    )
    _print(f"  started_at={flow.started_at}")
    if flow.kind == "tunnel":
        _print(f"  client->server={format_size(flow.bytes_client_to_server)}  "
               f"server->client={format_size(flow.bytes_server_to_client)}")
        if flow.error:
            _print(f"  error: {flow.error}")
        return
    _print(f"  Request headers ({len(flow.request_headers)}):")
    for name, value in flow.request_headers.items():
        _print(f"    {name}: {value}")
    _print_request_or_response_body("Request", flow.request_body, flow.request_body_size,
                                    flow.request_body_truncated, flow.request_text)
    _print(f"  Response headers ({len(flow.response_headers)}):")
    for name, value in flow.response_headers.items():
        _print(f"    {name}: {value}")
    if flow.status is not None:
        _print_request_or_response_body("Response", flow.response_body, flow.response_body_size,
                                        flow.response_body_truncated, flow.response_text)
    if flow.error:
        _print(f"  error: {flow.error}")


def _print_request_or_response_body(
    label: str, raw: bytes, total_size: int, truncated: bool, text: str
) -> None:
    if total_size == 0 and not raw:
        _print(f"  {label} body: (empty)")
        return
    suffix = f", stored {len(raw)} bytes" if truncated else ""
    if text:
        _print(f"  {label} body ({format_size(total_size)}{suffix}):")
        preview = text if len(text) <= 8000 else text[:8000] + "\n... [preview truncated]"
        for line in preview.splitlines() or [""]:
            _print("    " + line)
    else:
        _print(f"  {label} body: binary/unavailable ({format_size(total_size)}{suffix}; use --json for body_base64)")


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_OK
    try:
        return int(args.handler(args))
    except SystemExit:
        raise
    except FlowWaitTimeout as exc:
        if _json(args):
            _emit_json({"error": {"code": "timeout", "message": str(exc)}}, stream=sys.stderr)
        else:
            print(f"error: {exc}", file=sys.stderr)
        return EXIT_TIMEOUT
    except KeyboardInterrupt:
        return 130
    except ProxyNotRunningError as exc:
        _report_error(args, "not_running", str(exc), EXIT_ERROR)
        return EXIT_ERROR
    except ProxyAPIError as exc:
        _report_error(args, exc.code, exc.message, EXIT_ERROR)
        return EXIT_ERROR
    except (CliError, ProxyLoomError, DaemonError, MitmUnavailableError, ValueError, OSError) as exc:
        exit_code = exc.exit_code if isinstance(exc, CliError) else EXIT_ERROR
        _report_error(args, type(exc).__name__, str(exc), exit_code)
        return exit_code
    except BrokenPipeError:
        return EXIT_OK


def _report_error(args: argparse.Namespace, code: str, message: str, exit_code: int) -> None:
    if _json(args):
        try:
            payload = {"error": {"code": code, "message": message}}
            sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
    else:
        print(f"error: {message}", file=sys.stderr)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
