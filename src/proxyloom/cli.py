"""ProxyLoom command line: long-running service, stateless one-shot clients, and MCP stdio."""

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
from .ca import MitmUnavailableError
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
from .errors import (
    DaemonError,
    FlowWaitTimeout,
    ProxyLoomError,
)
from .mcp import MCPServer
from .models import Flow
from .server import ProxyServer
from .service_client import DEFAULT_API_PORT, ServiceClient, resolve_client_config
from .service_runtime import start_service_daemon, stop_service_daemon
from .service_server import ServiceServer
from .tool_specs import ToolError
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


# ----------------------------------------------------------------------
# Argument parsing
# ----------------------------------------------------------------------
def _add_common(parser: argparse.ArgumentParser) -> None:
    # SUPPRESS lets options work both before and after the subcommand without a
    # leaf parser's default overwriting a value parsed by its parent.
    parser.add_argument("--home", default=argparse.SUPPRESS, help="configuration/state directory (default: PROXYLOOM_HOME or ~/.proxyloom)")
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit machine-readable JSON")
    parser.add_argument("--api-url", default=argparse.SUPPRESS, help="ProxyLoom service URL (default: PROXYLOOM_API_URL, .env, service.json, or http://127.0.0.1:18788)")
    parser.add_argument("--env-file", default=argparse.SUPPRESS, help="path to a .env file with PROXYLOOM_API_URL / PROXYLOOM_TOKEN / PROXYLOOM_HOME")


def _add_serve_options(parser: argparse.ArgumentParser, include_wait: bool = False) -> None:
    parser.add_argument("--api-port", type=int, default=DEFAULT_API_PORT, help="loopback tool API port (default: 8788; 0 picks a free port)")
    parser.add_argument("--proxy-host", default=DEFAULT_PROXY_HOST, help="default proxy session bind host (default: 127.0.0.1)")
    parser.add_argument("--proxy-port", type=int, default=DEFAULT_PROXY_PORT, help="default proxy session port (default: 8080; 0 picks a free port)")
    parser.add_argument("--https", action="store_true", help="default session: enable opt-in HTTPS interception with a local CA")
    parser.add_argument("--upstream-ca", default=None, help="default session: extra CA bundle used to verify upstream TLS")
    parser.add_argument("--insecure-upstream", action="store_true", help="default session: disable upstream TLS verification (testing only)")
    parser.add_argument("--max-body-bytes", type=int, default=DEFAULT_MAX_BODY_BYTES, help="default session: stored body bytes per direction")
    parser.add_argument("--max-message-bytes", type=int, default=DEFAULT_MAX_MESSAGE_BYTES, help="default session: maximum buffered request/response body")
    parser.add_argument("--max-flows", type=int, default=DEFAULT_MAX_FLOWS, help="default session: maximum flows kept in memory")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="default session: upstream/client socket timeout in seconds")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], help="log verbosity")
    parser.add_argument("--no-default-proxy", action="store_true", help="do not auto-start a default proxy session")
    if include_wait:
        parser.add_argument("--wait", type=float, default=15.0, help="seconds to wait for service readiness")


def _add_session_start_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default=DEFAULT_PROXY_HOST, help="proxy bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=0, help="proxy listen port; 0 (default) picks a free loopback port")
    parser.add_argument("--https", action="store_true", help="enable opt-in HTTPS interception with the local CA")
    parser.add_argument("--upstream-ca", default=None, help="extra CA bundle used to verify upstream TLS")
    parser.add_argument("--insecure-upstream", action="store_true", help="disable upstream TLS verification (local testing only)")
    parser.add_argument("--max-body-bytes", type=int, default=DEFAULT_MAX_BODY_BYTES, help="stored body bytes per direction")
    parser.add_argument("--max-message-bytes", type=int, default=DEFAULT_MAX_MESSAGE_BYTES, help="maximum buffered request/response body")
    parser.add_argument("--max-flows", type=int, default=DEFAULT_MAX_FLOWS, help="maximum flows kept in memory")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="upstream/client socket timeout in seconds")


def _add_legacy_server_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default=DEFAULT_PROXY_HOST, help="legacy daemon bind host")
    parser.add_argument("--port", type=int, default=DEFAULT_PROXY_PORT, help="legacy daemon proxy port")
    parser.add_argument("--control-port", type=int, default=None, help="legacy control API port (default: proxy port + 1)")
    parser.add_argument("--https", action="store_true", help="enable HTTPS interception")
    parser.add_argument("--upstream-ca", default=None, help="extra CA bundle used to verify upstream TLS")
    parser.add_argument("--insecure-upstream", action="store_true", help="disable upstream TLS verification (testing only)")
    parser.add_argument("--max-body-bytes", type=int, default=DEFAULT_MAX_BODY_BYTES)
    parser.add_argument("--max-message-bytes", type=int, default=DEFAULT_MAX_MESSAGE_BYTES)
    parser.add_argument("--max-flows", type=int, default=DEFAULT_MAX_FLOWS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"])


def _add_flow_filter_options(
    parser: argparse.ArgumentParser,
    *,
    include_limit: bool,
    include_live: bool = False,
    include_file: bool = False,
    limit_default: int = 20,
) -> None:
    if include_live:
        parser.add_argument("--session", dest="session_id", default=None, help="live proxy session id (default: active session)")
    if include_file:
        parser.add_argument("-r", "--read-flows", dest="read_flows", default=None, metavar="FILE", help="read flows from a ProxyLoom JSON/NDJSON capture file instead of a live session")
    parser.add_argument("--kind", choices=["http", "tunnel"], default=None, help="filter by flow kind")
    parser.add_argument("--method", default=None, help="filter by HTTP method")
    parser.add_argument("--host", default=None, help="filter by host (shell wildcards accepted)")
    parser.add_argument("--status", type=int, default=None, help="filter by HTTP status code")
    parser.add_argument("--path", default=None, help="case-insensitive path substring filter")
    parser.add_argument("--search", default=None, help="case-insensitive URL/header/body search")
    parser.add_argument("--replay-of", dest="replay_of", default=None, help="only flows replayed from this original flow id")
    if include_limit:
        parser.add_argument("--limit", type=int, default=limit_default, help=f"maximum flows to return (default: {limit_default})")


def _add_sunny_start_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--port", type=int, default=0, help="SunnyNet listen port; 0 (default) picks a free loopback port")
    parser.add_argument("--install-cert", action="store_true", help="install SunnyNet's certificate into the system trust store (may require administrator)")
    parser.add_argument("--set-ie-proxy", action="store_true", help="set the system/IE proxy to this Sunny session")
    parser.add_argument("--random-ja3", action="store_true", help="enable SunnyNet random JA3")
    parser.add_argument("--process-name", action="append", default=[], metavar="NAME", help="capture process name (repeatable; opens a driver)")
    parser.add_argument("--process-pid", action="append", type=int, default=[], metavar="PID", help="capture process PID (repeatable; opens a driver)")
    parser.add_argument("--all-process", action="store_true", help="capture all processes through the SunnyNet driver")
    parser.add_argument("--driver-mode", type=int, choices=[0, 1, 2], default=None, help="driver: 0=Proxifier, 1=NFAPI, 2=TUN (default 0 when process capture is requested)")
    script_group = parser.add_mutually_exclusive_group()
    script_group.add_argument("--script", default=None, help="Full SDK script code to load after start")
    script_group.add_argument("--script-file", default=None, metavar="FILE", help="read Full SDK script code from a UTF-8 file")
    parser.add_argument("--proxy-url", default=None, help="optional upstream HTTP/SOCKS5 proxy URL")
    parser.add_argument("--proxy-timeout", type=int, default=30, help="upstream proxy timeout in seconds (default 30)")
    parser.add_argument("--dns-server", default=None, help="custom DNS server")
    parser.add_argument("--out-router-ip", default=None, help="outbound IP for upstream connections")
    tcp_group = parser.add_mutually_exclusive_group()
    tcp_group.add_argument("--must-tcp", dest="must_tcp", action="store_true", default=None, help="enable must-TCP behavior")
    tcp_group.add_argument("--no-must-tcp", dest="must_tcp", action="store_false", help="disable must-TCP behavior")
    parser.add_argument("--disable-tcp", action="store_true", help="disable non-HTTP TCP handling")
    parser.add_argument("--disable-udp", action="store_true", help="disable UDP handling")
    parser.add_argument("--hold", action="append", default=[], metavar="PROTOCOL[,PROTOCOL]", help="hold callbacks for http, websocket, wss, tcp, or udp until sunny release (repeatable/comma-separated)")
    parser.add_argument("--hold-timeout-ms", type=int, default=5000, help="maximum held-callback wait in ms (default 5000)")
    parser.add_argument("--max-events", type=int, default=5000, help="maximum events kept in memory (default 5000)")
    parser.add_argument("--max-body-bytes", type=int, default=1024 * 1024, help="maximum stored bytes per event/body/frame (default 1048576)")


def _add_sunny_filter_options(
    parser: argparse.ArgumentParser,
    *,
    include_session: bool = False,
    include_after: bool = False,
) -> None:
    if include_session:
        parser.add_argument("--session", dest="session_id", default=None, help="live Sunny session id (default: active Sunny session)")
    parser.add_argument("--protocol", choices=["http", "websocket", "wss", "tcp", "udp", "script"], default=None)
    parser.add_argument("--event-type", dest="event_type", default=None, help="event type (request, response, send, receive, ...)")
    parser.add_argument("--url", default=None, help="case-insensitive URL substring")
    parser.add_argument("--method", default=None, help="HTTP/WebSocket method")
    parser.add_argument("--pid", type=int, default=None, help="process id")
    parser.add_argument("--message-type", dest="message_type", default=None, help="WebSocket message type (text, binary, ping, ...)")
    parser.add_argument("--search", default=None, help="case-insensitive JSON substring search")
    if include_after:
        parser.add_argument("--after-id", dest="after_id", default=None, help="only events after this id, e.g. se_000001")


def _add_source_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--session", dest="session_id", default=None, help="live proxy session id (default: active session)")
    parser.add_argument("-r", "--read-flows", dest="read_flows", default=None, metavar="FILE", help="read flows from a ProxyLoom JSON/NDJSON capture file instead of a live session")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="proxyloom",
        description=(
            "Agent-friendly local proxy with a pure-Python HTTP/HTTPS engine and optional official "
            "SunnyNet Full SDK all-protocol backend. Run 'proxyloom serve' as the long-lived service; "
            "every other command performs one action, prints a result, and exits."
        ),
    )
    _add_common(parser)
    parser.add_argument("--version", action="version", version=f"proxyloom {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    version_parser = sub.add_parser("version", help="show the ProxyLoom version")
    _add_common(version_parser)
    version_parser.set_defaults(handler=_cmd_version)

    serve_parser = sub.add_parser("serve", help="run the long-lived proxy + tool HTTP service in the foreground")
    _add_common(serve_parser)
    _add_serve_options(serve_parser)
    serve_parser.set_defaults(handler=_cmd_serve)

    start_parser = sub.add_parser("start", help="start 'serve' as a detached background process and wait until ready")
    _add_common(start_parser)
    _add_serve_options(start_parser, include_wait=True)
    start_parser.set_defaults(handler=_cmd_start)

    status_parser = sub.add_parser("status", help="check the local service (one-shot request)")
    _add_common(status_parser)
    status_parser.set_defaults(handler=_cmd_status)

    stop_parser = sub.add_parser("stop", help="stop the local service (one-shot request)")
    _add_common(stop_parser)
    stop_parser.add_argument("--timeout", type=float, default=5.0, help="seconds to wait for shutdown")
    stop_parser.set_defaults(handler=_cmd_stop)

    mcp_parser = sub.add_parser("mcp", help="run an MCP stdio adapter over the local service")
    _add_common(mcp_parser)
    mcp_parser.add_argument("--log-level", default="WARNING", choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], help="stderr log verbosity (stdout is reserved for MCP protocol messages)")
    mcp_parser.set_defaults(handler=_cmd_mcp)

    tools_parser = sub.add_parser("tools", help="inspect or invoke the common tool layer")
    _add_common(tools_parser)
    tools_sub = tools_parser.add_subparsers(dest="tools_command", metavar="ACTION", required=True)
    tools_list_parser = tools_sub.add_parser("list", help="list MCP-exposed tools and JSON Schemas")
    _add_common(tools_list_parser)
    tools_list_parser.set_defaults(handler=_cmd_tools_list)
    tools_call_parser = tools_sub.add_parser("call", help="invoke one tool by name with JSON arguments")
    _add_common(tools_call_parser)
    tools_call_parser.add_argument("name", help="tool name, e.g. proxy_start")
    tools_call_parser.add_argument("--args", dest="arguments", default=None, help="JSON object with tool arguments")
    tools_call_parser.add_argument("--args-file", default=None, help="read tool arguments from a JSON file")
    tools_call_parser.set_defaults(handler=_cmd_tools_call)

    proxy_parser = sub.add_parser("proxy", help="manage live proxy sessions (one-shot commands)")
    _add_common(proxy_parser)
    proxy_sub = proxy_parser.add_subparsers(dest="proxy_command", metavar="ACTION", required=True)
    proxy_start_parser = proxy_sub.add_parser("start", help="start an additional proxy session")
    _add_common(proxy_start_parser)
    _add_session_start_options(proxy_start_parser)
    proxy_start_parser.set_defaults(handler=_cmd_proxy_start)
    proxy_list_parser = proxy_sub.add_parser("list", help="list proxy sessions")
    _add_common(proxy_list_parser)
    proxy_list_parser.add_argument("session_id", nargs="?", default=None, help="show only this session id")
    proxy_list_parser.set_defaults(handler=_cmd_proxy_list)
    proxy_stop_parser = proxy_sub.add_parser("stop", help="stop a proxy session")
    _add_common(proxy_stop_parser)
    proxy_stop_parser.add_argument("session_id", nargs="?", default=None, help="session to stop (default: active session)")
    proxy_stop_parser.set_defaults(handler=_cmd_proxy_stop)

    flows_parser = sub.add_parser("flows", help="inspect, wait for, replay, export, or clear captured flows")
    _add_common(flows_parser)
    flows_sub = flows_parser.add_subparsers(dest="flows_command", metavar="ACTION", required=True)

    list_parser = flows_sub.add_parser("list", help="list recent flows from the live service or an offline file")
    _add_common(list_parser)
    _add_flow_filter_options(list_parser, include_limit=True, include_live=True, include_file=True)
    list_parser.set_defaults(handler=_cmd_flows_list)

    get_parser = flows_sub.add_parser("get", help="show one complete flow")
    _add_common(get_parser)
    _add_source_options(get_parser)
    get_parser.add_argument("flow_id", help="flow id such as f_000001")
    get_parser.set_defaults(handler=_cmd_flows_get)

    wait_parser = flows_sub.add_parser("wait", help="wait for a new matching live flow")
    _add_common(wait_parser)
    _add_flow_filter_options(wait_parser, include_limit=False, include_live=True)
    wait_parser.add_argument("--timeout", type=float, default=10.0, help="maximum wait in seconds")
    wait_parser.add_argument("--after-id", default=None, help="ignore flows at or before this id")
    wait_parser.set_defaults(handler=_cmd_flows_wait)

    clear_parser = flows_sub.add_parser("clear", help="clear flows of a live session")
    _add_common(clear_parser)
    clear_parser.add_argument("--session", dest="session_id", default=None, help="live proxy session id (default: active session)")
    clear_parser.set_defaults(handler=_cmd_flows_clear)

    replay_parser = flows_sub.add_parser("replay", help="replay a captured HTTP flow upstream")
    _add_common(replay_parser)
    _add_replay_options(replay_parser)
    replay_parser.set_defaults(handler=_cmd_flows_replay)

    export_parser = flows_sub.add_parser("export", help="export flows as JSON, NDJSON, or HAR")
    _add_common(export_parser)
    _add_flow_filter_options(export_parser, include_limit=True, include_live=True, include_file=True, limit_default=5000)
    export_parser.add_argument("file", nargs="?", default=None, help="output file; omit or use - for stdout")
    export_parser.add_argument("--format", choices=["json", "ndjson", "har"], default="json", help="export format")
    export_parser.set_defaults(handler=_cmd_flows_export)

    # Top-level aliases kept for v1 compatibility.
    top_wait = sub.add_parser("wait", help="alias of 'flows wait' (one-shot)")
    _add_common(top_wait)
    _add_flow_filter_options(top_wait, include_limit=False, include_live=True)
    top_wait.add_argument("--timeout", type=float, default=10.0, help="maximum wait in seconds")
    top_wait.add_argument("--after-id", default=None, help="ignore flows at or before this id")
    top_wait.set_defaults(handler=_cmd_flows_wait)

    top_replay = sub.add_parser("replay", help="alias of 'flows replay' (one-shot)")
    _add_common(top_replay)
    _add_replay_options(top_replay)
    top_replay.set_defaults(handler=_cmd_flows_replay)

    ca_parser = sub.add_parser("ca", help="manage the local HTTPS interception CA (via the service)")
    _add_common(ca_parser)
    ca_sub = ca_parser.add_subparsers(dest="ca_command", metavar="ACTION", required=True)
    ca_show_parser = ca_sub.add_parser("show", help="show CA paths and fingerprint")
    _add_common(ca_show_parser)
    ca_show_parser.set_defaults(handler=_cmd_ca_show)
    ca_init_parser = ca_sub.add_parser("init", help="create the local CA if needed")
    _add_common(ca_init_parser)
    ca_init_parser.set_defaults(handler=_cmd_ca_init)

    sunny_parser = sub.add_parser("sunny", help="SunnyNet Full backend: sessions, all-protocol events, scripts, and full SDK API bridge")
    _add_common(sunny_parser)
    sunny_sub = sunny_parser.add_subparsers(dest="sunny_command", metavar="ACTION", required=True)

    sunny_start_parser = sunny_sub.add_parser("start", help="start a SunnyNet Full session (all protocols/events)")
    _add_common(sunny_start_parser)
    _add_sunny_start_options(sunny_start_parser)
    sunny_start_parser.set_defaults(handler=_cmd_sunny_start)
    sunny_list_parser = sunny_sub.add_parser("list", help="list SunnyNet Full sessions")
    _add_common(sunny_list_parser)
    sunny_list_parser.add_argument("session_id", nargs="?", default=None)
    sunny_list_parser.set_defaults(handler=_cmd_sunny_list)
    sunny_stop_parser = sunny_sub.add_parser("stop", help="stop a SunnyNet Full session")
    _add_common(sunny_stop_parser)
    sunny_stop_parser.add_argument("session_id", nargs="?", default=None)
    sunny_stop_parser.set_defaults(handler=_cmd_sunny_stop)

    sunny_events_parser = sunny_sub.add_parser("events", help="query, wait for, clear, or export Sunny events")
    _add_common(sunny_events_parser)
    sunny_events_sub = sunny_events_parser.add_subparsers(dest="sunny_events_command", metavar="EVENT_ACTION", required=True)
    sunny_events_list_parser = sunny_events_sub.add_parser("list", help="list Sunny events")
    _add_common(sunny_events_list_parser)
    _add_sunny_filter_options(sunny_events_list_parser, include_session=True)
    sunny_events_list_parser.add_argument("--limit", type=int, default=50, help="maximum events (default 50)")
    sunny_events_list_parser.add_argument("--full", action="store_true", help="include complete event objects (bodies/frames)")
    sunny_events_list_parser.set_defaults(handler=_cmd_sunny_events_list)
    sunny_event_get_parser = sunny_events_sub.add_parser("get", help="show one complete Sunny event")
    _add_common(sunny_event_get_parser)
    sunny_event_get_parser.add_argument("event_id", help="event id such as se_000001")
    sunny_event_get_parser.add_argument("--session", dest="session_id", default=None, help="Sunny session id (optional; default active)")
    sunny_event_get_parser.set_defaults(handler=_cmd_sunny_event_get)
    sunny_events_wait_parser = sunny_events_sub.add_parser("wait", help="wait for a matching new Sunny event")
    _add_common(sunny_events_wait_parser)
    _add_sunny_filter_options(sunny_events_wait_parser, include_session=True, include_after=True)
    sunny_events_wait_parser.add_argument("--timeout", type=float, default=10.0, help="maximum wait in seconds")
    sunny_events_wait_parser.set_defaults(handler=_cmd_sunny_events_wait)
    sunny_events_clear_parser = sunny_events_sub.add_parser("clear", help="clear Sunny events and journal")
    _add_common(sunny_events_clear_parser)
    sunny_events_clear_parser.add_argument("--session", dest="session_id", default=None)
    sunny_events_clear_parser.set_defaults(handler=_cmd_sunny_events_clear)
    sunny_events_export_parser = sunny_events_sub.add_parser("export", help="export Sunny events as JSON or NDJSON")
    _add_common(sunny_events_export_parser)
    _add_sunny_filter_options(sunny_events_export_parser, include_session=True, include_after=True)
    sunny_events_export_parser.add_argument("file", nargs="?", default=None, help="output file; omit or use - for stdout")
    sunny_events_export_parser.add_argument("--format", choices=["json", "ndjson"], default="json")
    sunny_events_export_parser.add_argument("--limit", type=int, default=5000)
    sunny_events_export_parser.set_defaults(handler=_cmd_sunny_events_export)

    sunny_script_parser = sunny_sub.add_parser("script", help="manage SunnyNet Full script code")
    _add_common(sunny_script_parser)
    sunny_script_sub = sunny_script_parser.add_subparsers(dest="sunny_script_command", metavar="SCRIPT_ACTION", required=True)
    sunny_script_set_parser = sunny_script_sub.add_parser("set", help="set script code on a running Sunny session")
    _add_common(sunny_script_set_parser)
    sunny_script_set_parser.add_argument("--session", dest="session_id", default=None)
    script_source = sunny_script_set_parser.add_mutually_exclusive_group(required=True)
    script_source.add_argument("--code", default=None, help="script code text")
    script_source.add_argument("--code-file", default=None, help="read script code from a UTF-8 file")
    sunny_script_set_parser.add_argument("--page", default=None, help="optional script page")
    sunny_script_set_parser.set_defaults(handler=_cmd_sunny_script_set)

    sunny_release_parser = sunny_sub.add_parser("release", help="release a held Sunny callback event")
    _add_common(sunny_release_parser)
    sunny_release_parser.add_argument("event_id", help="held event id")
    sunny_release_parser.add_argument("--session", dest="session_id", default=None)
    sunny_release_parser.set_defaults(handler=_cmd_sunny_release)

    sunny_object_parser = sunny_sub.add_parser("object", help="create/release official SDK auxiliary objects (CertManager, HTTPClient, Queue)")
    _add_common(sunny_object_parser)
    sunny_object_sub = sunny_object_parser.add_subparsers(dest="sunny_object_command", metavar="OBJECT_ACTION", required=True)
    sunny_object_create_parser = sunny_object_sub.add_parser("create", help="create a CertManager, HTTPClient, or Queue object")
    _add_common(sunny_object_create_parser)
    sunny_object_create_parser.add_argument("--session", dest="session_id", default=None)
    sunny_object_create_parser.add_argument("--kind", required=True, choices=["cert_manager", "http_client", "queue"])
    sunny_object_create_parser.add_argument("--identifier", default=None, help="Queue identifier (required for kind=queue)")
    sunny_object_create_parser.set_defaults(handler=_cmd_sunny_object_create)
    sunny_object_release_parser = sunny_object_sub.add_parser("release", help="release an SDK auxiliary object")
    _add_common(sunny_object_release_parser)
    sunny_object_release_parser.add_argument("--session", dest="session_id", default=None)
    sunny_object_release_parser.add_argument("object_id")
    sunny_object_release_parser.set_defaults(handler=_cmd_sunny_object_release)

    sunny_call_parser = sunny_sub.add_parser("call", help="call any official SunnyNet Python SDK method")
    _add_common(sunny_call_parser)
    sunny_call_parser.add_argument("--session", dest="session_id", default=None)
    sunny_call_parser.add_argument("--target", required=True, choices=["session", "event", "object", "tcp_tools", "udp_tools", "websocket_tools", "tools"])
    sunny_call_parser.add_argument("--method", required=True)
    sunny_call_parser.add_argument("--args", dest="arguments", default="[]", help="JSON array of positional arguments (default [])")
    sunny_call_parser.add_argument("--args-file", default=None, help="read positional arguments JSON array from a file")
    sunny_call_parser.add_argument("--event-id", default=None)
    sunny_call_parser.add_argument("--object", dest="object_name", default="event", choices=["event", "request", "response"])
    sunny_call_parser.add_argument("--object-id", default=None)
    sunny_call_parser.set_defaults(handler=_cmd_sunny_call)

    sunny_catalog_parser = sunny_sub.add_parser("catalog", help="show the complete official SunnyNet Python SDK API catalog")
    _add_common(sunny_catalog_parser)
    sunny_catalog_parser.add_argument("--session", dest="session_id", default=None)
    sunny_catalog_parser.set_defaults(handler=_cmd_sunny_catalog)

    run_parser = sub.add_parser("run", help="legacy v1 foreground daemon with the old control API")
    _add_common(run_parser)
    _add_legacy_server_options(run_parser)
    run_parser.set_defaults(handler=_cmd_run)
    return parser


def _add_replay_options(parser: argparse.ArgumentParser) -> None:
    _add_source_options(parser)
    parser.add_argument("flow_id", help="captured HTTP flow id to replay")
    parser.add_argument("--header", action="append", default=[], metavar="NAME:VALUE", help="override/add a request header")
    parser.add_argument("--remove-header", action="append", default=[], metavar="NAME", help="remove a request header")
    body_group = parser.add_mutually_exclusive_group()
    body_group.add_argument("--body", default=None, help="replace the request body with UTF-8 text")
    body_group.add_argument("--body-file", default=None, help="replace the request body with bytes from a file")
    body_group.add_argument("--body-base64", default=None, help="replace the request body with base64-decoded bytes")
    parser.add_argument("--timeout", type=float, default=None, help="upstream timeout in seconds")


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------
def _home(args: argparse.Namespace) -> Path:
    return resolve_home(getattr(args, "home", None))


def _configured_home(args: argparse.Namespace) -> Path:
    """Home after considering --home, process env, and .env (without needing a token)."""
    config = resolve_client_config(
        home=getattr(args, "home", None),
        env_file=getattr(args, "env_file", None),
    )
    return config.home


def _json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False))


def _emit_json(payload: Any, *, stream: Any = None) -> None:
    target = stream or sys.stdout
    target.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    target.flush()


def _print(message: str = "") -> None:
    print(message, flush=True)


def _client(args: argparse.Namespace) -> ServiceClient:
    return ServiceClient(
        home=getattr(args, "home", None),
        api_url=getattr(args, "api_url", None),
        env_file=getattr(args, "env_file", None),
    )


def _resolve_file_arg(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    return str(Path(value).expanduser().resolve())


def _filter_arguments(args: argparse.Namespace, *, include_file: bool = True, include_session: bool = True) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for name in ("kind", "method", "host", "status", "path", "search", "replay_of"):
        value = getattr(args, name, None)
        if value is not None:
            payload[name] = value
    if include_session and getattr(args, "session_id", None):
        payload["session_id"] = args.session_id
    if include_file and getattr(args, "read_flows", None):
        payload["file"] = _resolve_file_arg(args.read_flows)
    return payload


# ----------------------------------------------------------------------
# Service lifecycle commands
# ----------------------------------------------------------------------
def _cmd_version(args: argparse.Namespace) -> int:
    if _json(args):
        _emit_json({"name": "proxyloom", "version": __version__})
    else:
        _print(f"proxyloom {__version__}")
    return EXIT_OK


def _cmd_serve(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
    )
    home_path = _configured_home(args)
    default_proxy_options = {
        "host": args.proxy_host,
        "port": args.proxy_port,
        "https": args.https,
        "upstream_ca_file": args.upstream_ca,
        "insecure_upstream": args.insecure_upstream,
        "max_body_bytes": args.max_body_bytes,
        "max_message_bytes": args.max_message_bytes,
        "max_flows": args.max_flows,
        "timeout": args.timeout,
        "log_level": args.log_level,
    }
    server = ServiceServer(
        home=home_path,
        api_port=args.api_port,
        env_file=getattr(args, "env_file", None),
        auto_default_proxy=not args.no_default_proxy,
        default_proxy_options=default_proxy_options,
    )

    async def runner() -> None:
        await server.start()
        loop = asyncio.get_running_loop()

        def request_stop(*_ignored: Any) -> None:
            loop.call_soon_threadsafe(server.request_shutdown)

        previous: dict[int, Any] = {}
        for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
            if sig is None:
                continue
            try:
                previous[sig] = signal.getsignal(sig)
                signal.signal(sig, request_stop)
            except (ValueError, OSError):
                pass
        status = server.status_dict()
        if _json(args):
            _emit_json({"event": "service_started", "status": status})
        else:
            print(f"ProxyLoom {__version__} service is running (pid {status['pid']})", file=sys.stderr, flush=True)
            print(f"  API URL : {server.api_url}", file=sys.stderr, flush=True)
            for session in status.get("sessions", []):
                marker = " (active)" if session["session_id"] == status.get("active_session_id") else ""
                print(f"  Proxy   : {session['proxy_url']}  [{session['session_id']}]{marker}", file=sys.stderr, flush=True)
            print(f"  Home    : {server.home}", file=sys.stderr, flush=True)
            print("  MCP     : proxyloom mcp", file=sys.stderr, flush=True)
            print("Press Ctrl+C to stop the service.", file=sys.stderr, flush=True)
        try:
            await server.serve_forever()
        finally:
            await server.stop()
            for sig, handler in previous.items():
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
    if args.wait <= 0:
        raise CliError("--wait must be positive")
    home_path = _configured_home(args)
    status = start_service_daemon(
        home=home_path,
        wait=args.wait,
        api_port=args.api_port,
        proxy_host=args.proxy_host,
        proxy_port=args.proxy_port,
        https=args.https,
        upstream_ca_file=args.upstream_ca,
        insecure_upstream=args.insecure_upstream,
        max_body_bytes=args.max_body_bytes,
        max_message_bytes=args.max_message_bytes,
        max_flows=args.max_flows,
        timeout=args.timeout,
        log_level=args.log_level,
        auto_default_proxy=not args.no_default_proxy,
        env_file=getattr(args, "env_file", None),
    )
    if _json(args):
        _emit_json(status)
    else:
        _print(f"ProxyLoom {__version__} service started (pid {status.get('pid')})")
        _print(f"  API URL : {status['api']['url']}")
        for session in status.get("sessions", []):
            if session["session_id"] == status.get("default_session_id"):
                _print(f"  Proxy   : {session['proxy_url']}")
        _print(f"  Home    : {status.get('home')}")
        _print("  Stop    : proxyloom stop")
    return EXIT_OK


def _cmd_status(args: argparse.Namespace) -> int:
    client = _client(args)
    if not client.is_running():
        if _json(args):
            _emit_json({"running": False, "home": str(client.config.home), "api_url": client.api_url})
        else:
            _print(f"ProxyLoom service is not running (API: {client.api_url}).")
            _print("Start it in a terminal with: proxyloom serve")
        return EXIT_NOT_RUNNING
    try:
        status = client.status()
    except ToolError as exc:
        if exc.code == "service_unavailable":
            if _json(args):
                _emit_json({"running": False, "home": str(client.config.home), "api_url": client.api_url})
            else:
                _print(f"ProxyLoom service is not running (API: {client.api_url}).")
                _print("Start it in a terminal with: proxyloom serve")
            return EXIT_NOT_RUNNING
        raise
    if _json(args):
        _emit_json(status)
    else:
        _print(f"ProxyLoom {status.get('version')} service is running (pid {status.get('pid')})")
        _print(f"  API URL : {status['api']['url']}")
        _print(f"  Home    : {status.get('home')}")
        _print(f"  Started : {status.get('started_at')} (uptime {float(status.get('uptime_ms', 0)) / 1000:.1f}s)")
        sessions = status.get("sessions", [])
        if not sessions:
            _print("  Proxies : (no active sessions; use 'proxyloom proxy start')")
        for session in sessions:
            marker = " *active*" if session["session_id"] == status.get("active_session_id") else ""
            stats = session.get("stats", {})
            _print(
                f"  Proxy   : {session['proxy_url']} [{session['session_id']}]{marker}  "
                f"https={'yes' if session['https'] else 'no'}  "
                f"flows={stats.get('in_memory', 0)}/{stats.get('captured_total', 0)} captured"
            )
    return EXIT_OK


def _cmd_stop(args: argparse.Namespace) -> int:
    if args.timeout <= 0:
        raise CliError("--timeout must be positive")
    client = _client(args)
    result = stop_service_daemon(client, timeout=args.timeout)
    if _json(args):
        _emit_json(result)
    elif result.get("stopped"):
        _print("ProxyLoom service stopped.")
    else:
        _print("ProxyLoom service is not running.")
    return EXIT_OK


def _cmd_mcp(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
    )
    client = ServiceClient(
        home=getattr(args, "home", None),
        api_url=getattr(args, "api_url", None),
        env_file=getattr(args, "env_file", None),
    )
    server = MCPServer(client)
    return server.serve_stdio()


# ----------------------------------------------------------------------
# Tool / proxy / flow commands
# ----------------------------------------------------------------------
def _cmd_tools_list(args: argparse.Namespace) -> int:
    tools = _client(args).list_tools()
    if _json(args):
        _emit_json(tools)
    else:
        for tool in tools:
            _print(f"{tool['name']}: {tool.get('title', '')}")
            _print(f"  {tool.get('description', '')}")
    return EXIT_OK


def _cmd_tools_call(args: argparse.Namespace) -> int:
    if args.arguments is not None and args.args_file is not None:
        raise CliError("use either --args or --args-file, not both", EXIT_USAGE)
    if args.args_file is not None:
        try:
            raw = Path(args.args_file).read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise CliError(f"could not read --args-file: {exc}") from exc
    else:
        raw = args.arguments if args.arguments is not None else "{}"
    try:
        arguments = json.loads(raw)
    except ValueError as exc:
        raise CliError(f"tool arguments must be valid JSON: {exc}", EXIT_USAGE) from exc
    if not isinstance(arguments, dict):
        raise CliError("tool arguments must be a JSON object", EXIT_USAGE)
    result = _client(args).call_tool(args.name, arguments)
    _emit_json(result)
    return EXIT_OK


def _cmd_proxy_start(args: argparse.Namespace) -> int:
    arguments = {
        "host": args.host,
        "port": args.port,
        "https": args.https,
        "insecure_upstream": args.insecure_upstream,
        "max_body_bytes": args.max_body_bytes,
        "max_message_bytes": args.max_message_bytes,
        "max_flows": args.max_flows,
        "timeout": args.timeout,
    }
    if args.upstream_ca:
        arguments["upstream_ca_file"] = _resolve_file_arg(args.upstream_ca)
    result = _client(args).call_tool("proxy_start", arguments)
    session = result["session"]
    if _json(args):
        _emit_json(result)
    else:
        _print(f"Proxy session started: {session['session_id']}")
        _print(f"  Proxy URL : {session['proxy_url']}")
        _print(f"  HTTPS     : {'enabled' if session['https'] else 'CONNECT tunnel only'}")
        if session.get("ca_cert"):
            _print(f"  CA cert   : {session['ca_cert']}")
        _print(f"  Journal   : {session['journal_path']}")
    return EXIT_OK


def _cmd_proxy_list(args: argparse.Namespace) -> int:
    arguments = {"session_id": args.session_id} if args.session_id else {}
    result = _client(args).call_tool("proxy_list", arguments)
    if _json(args):
        _emit_json(result)
    else:
        active_id = result.get("active_session_id")
        for session in result.get("sessions", []):
            stats = session.get("stats", {})
            marker = " *active*" if session["session_id"] == active_id else ""
            _print(
                f"{session['session_id']}{marker}  {session['proxy_url']}  "
                f"https={'yes' if session['https'] else 'no'}  "
                f"captured={stats.get('captured_total', 0)} in_memory={stats.get('in_memory', 0)}"
            )
        if result.get("sessions") == []:
            _print("No active proxy sessions.")
    return EXIT_OK


def _cmd_proxy_stop(args: argparse.Namespace) -> int:
    arguments = {"session_id": args.session_id} if args.session_id else {}
    result = _client(args).call_tool("proxy_stop", arguments)
    session = result["session"]
    if _json(args):
        _emit_json(result)
    else:
        _print(f"Proxy session stopped: {session['session_id']} (captured {session['stats'].get('captured_total', 0)} flow(s))")
    return EXIT_OK


def _cmd_flows_list(args: argparse.Namespace) -> int:
    if not 1 <= args.limit <= 5000:
        raise CliError("--limit must be between 1 and 5000", EXIT_USAGE)
    arguments = _filter_arguments(args)
    arguments["limit"] = args.limit
    result = _client(args).call_tool("flows_list", arguments)
    rows = result["flows"]
    if _json(args):
        _emit_json(rows)
        return EXIT_OK
    if not rows:
        _print("No flows captured.")
        return EXIT_OK
    _print(f"{'ID':<9} {'KIND':<7} {'STATUS':<6} {'METHOD':<8} {'MS':>8} {'SIZE':>10}  URL")
    for row in rows:
        _print(_format_flow_row(row))
    if int(result.get("total", len(rows))) > len(rows):
        _print(f"... showing {len(rows)} of {result['total']} matching flow(s)")
    return EXIT_OK


def _format_flow_row(row: dict[str, Any]) -> str:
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
    return (
        f"{row.get('id', ''):<9} {row.get('kind', ''):<7} {status:<6} {row.get('method', ''):<8} "
        f"{float(row.get('duration_ms', 0.0)):>8.1f} {body_size:>10}  {url}"
    )


def _cmd_flows_get(args: argparse.Namespace) -> int:
    arguments: dict[str, Any] = {"flow_id": args.flow_id}
    if args.session_id:
        arguments["session_id"] = args.session_id
    if args.read_flows:
        arguments["file"] = _resolve_file_arg(args.read_flows)
    result = _client(args).call_tool("flows_get", arguments)
    flow = result["flow"]
    if _json(args):
        _emit_json(flow)
    else:
        _print_flow(Flow.from_dict(flow))
    return EXIT_OK


def _cmd_flows_wait(args: argparse.Namespace) -> int:
    if args.timeout <= 0:
        raise CliError("--timeout must be positive", EXIT_USAGE)
    arguments = _filter_arguments(args, include_file=False)
    arguments["timeout"] = args.timeout
    if args.after_id:
        arguments["after_id"] = args.after_id
    result = _client(args).call_tool("flows_wait", arguments)
    flow = result["flow"]
    if _json(args):
        _emit_json(flow)
    else:
        status = flow["status"] if flow.get("status") is not None else "ERR"
        _print(f"{flow['id']} {status} {flow['method']} {flow['url']} ({float(flow.get('duration_ms', 0)):.1f} ms)")
        _print(f"Inspect it with: proxyloom flows get {flow['id']} --json")
    return EXIT_OK


def _cmd_flows_clear(args: argparse.Namespace) -> int:
    arguments = {"session_id": args.session_id} if args.session_id else {}
    result = _client(args).call_tool("flows_clear", arguments)
    if _json(args):
        _emit_json(result)
    else:
        _print(f"Cleared {result.get('cleared', 0)} flow(s).")
    return EXIT_OK


def _cmd_flows_export(args: argparse.Namespace) -> int:
    if not 1 <= args.limit <= 5000:
        raise CliError("--limit must be between 1 and 5000", EXIT_USAGE)
    arguments = _filter_arguments(args)
    arguments["format"] = args.format
    arguments["limit"] = args.limit
    to_file = args.file is not None and args.file != "-"
    if to_file:
        arguments["output_path"] = _resolve_file_arg(args.file)
    result = _client(args).call_tool("flows_export", arguments)
    if not to_file:
        sys.stdout.write(result.get("content", ""))
        sys.stdout.flush()
        return EXIT_OK
    if _json(args):
        _emit_json(
            {
                "path": result.get("path"),
                "format": result.get("format"),
                "flows": result.get("count"),
                "source": result.get("source"),
            }
        )
    else:
        _print(f"Exported {result.get('count', 0)} flow(s) to {result.get('path')} as {result.get('format')}.")
    return EXIT_OK


def _cmd_flows_replay(args: argparse.Namespace) -> int:
    arguments: dict[str, Any] = {"flow_id": args.flow_id}
    if args.session_id:
        arguments["session_id"] = args.session_id
    if args.read_flows:
        arguments["file"] = _resolve_file_arg(args.read_flows)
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
    if headers:
        arguments["headers"] = headers
    if args.body is not None:
        arguments["body_text"] = args.body
    elif args.body_file is not None:
        try:
            raw_body = Path(args.body_file).read_bytes()
        except OSError as exc:
            raise CliError(f"could not read --body-file: {exc}") from exc
        arguments["body_base64"] = base64.b64encode(raw_body).decode("ascii")
    elif args.body_base64 is not None:
        try:
            base64.b64decode(args.body_base64.encode("ascii"), validate=True)
        except Exception as exc:  # noqa: BLE001 - binascii.Error, ValueError
            raise CliError(f"--body-base64 is not valid base64: {exc}", EXIT_USAGE) from exc
        arguments["body_base64"] = args.body_base64
    if args.timeout is not None:
        if not 0.05 <= args.timeout <= 300:
            raise CliError("--timeout must be between 0.05 and 300 seconds", EXIT_USAGE)
        arguments["timeout"] = args.timeout
    result = _client(args).call_tool("flows_replay", arguments)
    flow = result["flow"]
    if _json(args):
        _emit_json(flow)
    else:
        _print_replay_result(Flow.from_dict(flow))
    return EXIT_OK


def _print_replay_result(flow: Flow) -> None:
    status = flow.status if flow.status is not None else "ERROR"
    target = f"{flow.method} {flow.url}"
    if flow.error:
        _print(f"Replay {flow.id} (of {flow.replay_of}) failed: {flow.error}")
    else:
        _print(f"Replay {flow.id} (of {flow.replay_of}) -> {status} {target} ({flow.duration_ms:.1f} ms)")
    _print(f"Inspect it with: proxyloom flows get {flow.id} --json")


# ----------------------------------------------------------------------
# SunnyNet Full backend
# ----------------------------------------------------------------------
def _sunny_filter_arguments(args: argparse.Namespace, *, include_after: bool = True) -> dict[str, Any]:
    names = ["protocol", "event_type", "url", "method", "pid", "message_type", "search"]
    if include_after:
        names.append("after_id")
    arguments: dict[str, Any] = {}
    for name in names:
        value = getattr(args, name, None)
        if value is not None:
            arguments[name] = value
    return arguments


def _cmd_sunny_start(args: argparse.Namespace) -> int:
    arguments: dict[str, Any] = {
        "port": args.port,
        "install_cert": args.install_cert,
        "set_ie_proxy": args.set_ie_proxy,
        "random_ja3": args.random_ja3,
        "process_all": args.all_process,
        "proxy_timeout": args.proxy_timeout,
        "disable_tcp": args.disable_tcp,
        "disable_udp": args.disable_udp,
        "hold_timeout_ms": args.hold_timeout_ms,
        "max_events": args.max_events,
        "max_body_bytes": args.max_body_bytes,
    }
    if args.process_name:
        arguments["process_names"] = args.process_name
    if args.process_pid:
        arguments["process_pids"] = args.process_pid
    if args.driver_mode is not None:
        arguments["driver_mode"] = args.driver_mode
    if args.proxy_url:
        arguments["proxy_url"] = args.proxy_url
    for name, attr in (("dns_server", "dns_server"), ("out_router_ip", "out_router_ip"), ("must_tcp", "must_tcp")):
        value = getattr(args, attr)
        if value is not None:
            arguments[name] = value
    holds: list[str] = []
    for spec in args.hold:
        holds.extend(part.strip().lower() for part in spec.split(",") if part.strip())
    if holds:
        arguments["hold_protocols"] = holds
    if args.script is not None:
        arguments["script_code"] = args.script
    elif args.script_file is not None:
        try:
            arguments["script_code"] = Path(args.script_file).read_text(encoding="utf-8")
        except OSError as exc:
            raise CliError(f"could not read --script-file: {exc}", EXIT_USAGE) from exc
    result = _client(args).call_tool("sunny_start", arguments)
    session = result["session"]
    if _json(args):
        _emit_json(result)
        return EXIT_OK
    _print(f"SunnyNet Full session started: {session['session_id']}")
    _print(f"  proxy: {session['proxy_url']}")
    _print(
        f"  SDK {session.get('sdk_version')} / engine {session.get('engine_version')} / script support: "
        f"{'yes' if session.get('script_supported') else 'no'}"
    )
    holds_sorted = session.get("options", {}).get("hold_protocols") or []
    if holds_sorted:
        _print(f"  holding: {', '.join(holds_sorted)} (timeout {session['options'].get('hold_timeout_ms')} ms; release with: proxyloom sunny release EVENT_ID)")
    _print(f"  journal: {session.get('journal_path')}")
    return EXIT_OK


def _cmd_sunny_list(args: argparse.Namespace) -> int:
    arguments: dict[str, Any] = {}
    if args.session_id:
        arguments["session_id"] = args.session_id
    result = _client(args).call_tool("sunny_list", arguments)
    if _json(args):
        _emit_json(result)
        return EXIT_OK
    sessions = result.get("sessions", [])
    if not sessions:
        _print("No SunnyNet sessions.")
        return EXIT_OK
    for session in sessions:
        state = "running" if session.get("running") else "stopped"
        marker = " *" if session.get("active") else ""
        events = session.get("events", {})
        _print(
            f"{session.get('session_id')}{marker} {state} {session.get('proxy_url')} "
            f"SDK {session.get('sdk_version')}/{session.get('engine_version')} "
            f"scripts={'yes' if session.get('script_supported') else 'no'} "
            f"events={events.get('captured_total', 0)} in_memory={events.get('in_memory', 0)}"
        )
    return EXIT_OK


def _cmd_sunny_stop(args: argparse.Namespace) -> int:
    arguments = {"session_id": args.session_id} if args.session_id else {}
    result = _client(args).call_tool("sunny_stop", arguments)
    if _json(args):
        _emit_json(result)
        return EXIT_OK
    session = result["session"]
    _print(f"SunnyNet Full session stopped: {session['session_id']} (captured {session.get('events', {}).get('captured_total', 0)} event(s))")
    _print(f"  journal: {session.get('journal_path')}")
    return EXIT_OK


def _format_sunny_row(row: dict[str, Any]) -> str:
    status = "-" if row.get("status") is None else str(row.get("status"))
    target = str(row.get("url") or "")
    if not target:
        local = row.get("local_addr") or ""
        remote = row.get("remote_addr") or ""
        target = f"{local} -> {remote}" if (local or remote) else (row.get("event_type") or "").lower()
    if len(target) > 105:
        target = target[:102] + "..."
    flags = " [HELD]" if row.get("held") and not row.get("released") else ""
    return (
        f"{row.get('id', ''):<10} {row.get('protocol', ''):<9} {row.get('event_type', ''):<18} "
        f"{row.get('method') or '-':<6} {status:<4} {str(row.get('pid') if row.get('pid') is not None else '-'):>7} "
        f"{format_size(int(row.get('size') or 0)):>9}  {target}{flags}"
    )


def _cmd_sunny_events_list(args: argparse.Namespace) -> int:
    if not 1 <= args.limit <= 5000:
        raise CliError("--limit must be between 1 and 5000", EXIT_USAGE)
    arguments = _sunny_filter_arguments(args)
    arguments["limit"] = args.limit
    if args.full:
        arguments["full"] = True
    if args.session_id:
        arguments["session_id"] = args.session_id
    result = _client(args).call_tool("sunny_events_list", arguments)
    rows = result["events"]
    if _json(args):
        _emit_json(rows)
        return EXIT_OK
    if not rows:
        _print("No Sunny events captured.")
        return EXIT_OK
    if args.full:
        for index, event in enumerate(rows):
            if index:
                _print("")
            _print_sunny_event(event)
        return EXIT_OK
    _print(f"{'ID':<10} {'PROTOCOL':<9} {'EVENT':<18} {'METHOD':<6} {'STAT':<4} {'PID':>7} {'SIZE':>9}  TARGET")
    for row in rows:
        _print(_format_sunny_row(row))
    if int(result.get("total", len(rows))) > len(rows):
        _print(f"... showing {len(rows)} of {result['total']} matching event(s)")
    return EXIT_OK


def _sunny_body_preview(label: str, data: dict[str, Any]) -> None:
    size = int(data.get("body_size", 0) or 0)
    truncated = bool(data.get("body_truncated"))
    _print(f"  {label} ({format_size(size)}{', stored prefix only' if truncated else ''}):")
    text = str(data.get("body_text") or "")
    if text:
        lines = text.splitlines()
        for line in lines[:12]:
            _print("    " + (line[:400] + ("..." if len(line) > 400 else "")))
        if len(lines) > 12:
            _print(f"    ... ({len(lines)} lines; use --json for full body_base64)")
    else:
        _print("    (binary or empty; use --json for body_base64)")


def _print_sunny_event(event: dict[str, Any]) -> None:
    _print(
        f"{event.get('id')} protocol={event.get('protocol')} event={event.get('event_type')} "
        f"code={event.get('event_code')} pid={event.get('pid')} theology_id={event.get('theology_id')} "
        f"message_id={event.get('message_id')} time={event.get('timestamp')}"
    )
    if event.get("held"):
        if event.get("hold_expired"):
            state = "held -> EXPIRED"
        elif event.get("released"):
            state = "held -> released"
        else:
            state = f"HELD (release with: proxyloom sunny release {event.get('id')})"
        _print(f"  hold: {state}")
    if event.get("method") or event.get("url"):
        _print(f"  {event.get('method') or ''} {event.get('url') or ''}")
    if event.get("secure") is not None:
        _print(f"  secure: {event.get('secure')}  message_type: {event.get('message_type')} ({event.get('message_type_code')})")
    if event.get("local_addr") or event.get("remote_addr"):
        _print(f"  {event.get('local_addr')} -> {event.get('remote_addr')}")
    if event.get("status") is not None:
        _print(f"  status: {event.get('status')}")
    if event.get("error"):
        _print(f"  error: {event.get('error')}")
    if isinstance(event.get("request"), dict):
        request = event["request"]
        headers = request.get("headers") or {}
        if headers:
            _print("  request headers:")
            for name, value in list(headers.items())[:30]:
                _print(f"    {name}: {value}")
        _sunny_body_preview("request body", request)
    if isinstance(event.get("response"), dict):
        response = event["response"]
        headers = response.get("headers") or {}
        if headers:
            _print("  response headers:")
            for name, value in list(headers.items())[:30]:
                _print(f"    {name}: {value}")
        _sunny_body_preview("response body", response)
    if event.get("data_size") is not None:
        _print(f"  data ({format_size(int(event.get('data_size') or 0))}{', stored prefix only' if event.get('data_truncated') else ''}):")
        text = str(event.get("data_text") or "")
        if text:
            for line in text.splitlines()[:12]:
                _print("    " + (line[:400] + ("..." if len(line) > 400 else "")))
        else:
            _print("    (binary or empty; use --json for data_base64)")
    if event.get("script") is not None:
        _print("  script:")
        for line in str(event.get("script") or "").splitlines()[:20]:
            _print("    " + line[:500])
        if event.get("result") is not None:
            _print(f"  result: {event.get('result')}")


def _cmd_sunny_event_get(args: argparse.Namespace) -> int:
    arguments: dict[str, Any] = {"event_id": args.event_id}
    if args.session_id:
        arguments["session_id"] = args.session_id
    result = _client(args).call_tool("sunny_event_get", arguments)
    event = result["event"]
    if _json(args):
        _emit_json(event)
    else:
        _print_sunny_event(event)
    return EXIT_OK


def _cmd_sunny_events_wait(args: argparse.Namespace) -> int:
    if args.timeout <= 0:
        raise CliError("--timeout must be positive", EXIT_USAGE)
    arguments = _sunny_filter_arguments(args)
    arguments["timeout"] = args.timeout
    if args.session_id:
        arguments["session_id"] = args.session_id
    result = _client(args).call_tool("sunny_events_wait", arguments)
    event = result["event"]
    if _json(args):
        _emit_json(event)
    else:
        _print_sunny_event(event)
    return EXIT_OK


def _cmd_sunny_events_clear(args: argparse.Namespace) -> int:
    arguments = {"session_id": args.session_id} if args.session_id else {}
    result = _client(args).call_tool("sunny_events_clear", arguments)
    if _json(args):
        _emit_json(result)
    else:
        _print(f"Cleared {result.get('cleared', 0)} Sunny event(s).")
    return EXIT_OK


def _cmd_sunny_events_export(args: argparse.Namespace) -> int:
    if not 1 <= args.limit <= 5000:
        raise CliError("--limit must be between 1 and 5000", EXIT_USAGE)
    arguments = _sunny_filter_arguments(args)
    arguments["format"] = args.format
    arguments["limit"] = args.limit
    if args.session_id:
        arguments["session_id"] = args.session_id
    to_file = args.file is not None and args.file != "-"
    if to_file:
        arguments["output_path"] = _resolve_file_arg(args.file)
    result = _client(args).call_tool("sunny_events_export", arguments)
    if not to_file:
        sys.stdout.write(result.get("content", ""))
        sys.stdout.flush()
        return EXIT_OK
    if _json(args):
        _emit_json(
            {
                "path": result.get("path"),
                "format": result.get("format"),
                "events": result.get("count"),
                "session_id": result.get("session_id"),
                "source": result.get("source"),
            }
        )
    else:
        _print(f"Exported {result.get('count', 0)} Sunny event(s) to {result.get('path')} as {result.get('format')}.")
    return EXIT_OK


def _cmd_sunny_script_set(args: argparse.Namespace) -> int:
    if args.code is not None:
        code = args.code
    else:
        try:
            code = Path(args.code_file).read_text(encoding="utf-8")
        except OSError as exc:
            raise CliError(f"could not read --code-file: {exc}", EXIT_USAGE) from exc
    arguments: dict[str, Any] = {"code": code}
    if args.session_id:
        arguments["session_id"] = args.session_id
    if args.page is not None:
        arguments["page"] = args.page
    result = _client(args).call_tool("sunny_script_set", arguments)
    if _json(args):
        _emit_json(result)
    else:
        _print(f"Sunny script set on {result.get('session_id')} (Full support: {result.get('supported')}).")
        if result.get("message"):
            _print(f"  SDK message: {result.get('message')}")
    return EXIT_OK


def _cmd_sunny_release(args: argparse.Namespace) -> int:
    arguments: dict[str, Any] = {"event_id": args.event_id}
    if args.session_id:
        arguments["session_id"] = args.session_id
    result = _client(args).call_tool("sunny_event_release", arguments)
    if _json(args):
        _emit_json(result)
    else:
        if result.get("was_held"):
            _print(f"Released held Sunny event {result.get('event_id')}.")
        else:
            _print(f"Sunny event {result.get('event_id')} was not held ({result.get('reason', 'already released')}).")
    return EXIT_OK


def _cmd_sunny_object_create(args: argparse.Namespace) -> int:
    arguments: dict[str, Any] = {"kind": args.kind}
    if args.session_id:
        arguments["session_id"] = args.session_id
    if args.identifier is not None:
        arguments["identifier"] = args.identifier
    result = _client(args).call_tool("sunny_object_create", arguments)
    if _json(args):
        _emit_json(result)
    else:
        _print(f"Created Sunny {result.get('kind')} object: {result.get('object_id')}")
    return EXIT_OK


def _cmd_sunny_object_release(args: argparse.Namespace) -> int:
    arguments: dict[str, Any] = {"object_id": args.object_id}
    if args.session_id:
        arguments["session_id"] = args.session_id
    result = _client(args).call_tool("sunny_object_release", arguments)
    if _json(args):
        _emit_json(result)
    else:
        _print(f"Released Sunny object {result.get('object_id')}.")
    return EXIT_OK


def _cmd_sunny_call(args: argparse.Namespace) -> int:
    source = args.args_file if args.args_file is not None else args.arguments
    try:
        if args.args_file is not None:
            parsed = json.loads(Path(args.args_file).read_text(encoding="utf-8"))
        else:
            parsed = json.loads(source)
    except (OSError, ValueError) as exc:
        raise CliError(f"could not parse --args/--args-file JSON: {exc}", EXIT_USAGE) from exc
    if not isinstance(parsed, list):
        raise CliError("--args/--args-file must contain a JSON array of positional arguments", EXIT_USAGE)
    arguments: dict[str, Any] = {"target": args.target, "method": args.method, "args": parsed}
    if args.session_id:
        arguments["session_id"] = args.session_id
    if args.event_id is not None:
        arguments["event_id"] = args.event_id
    if args.object_name != "event":
        arguments["object"] = args.object_name
    if args.object_id is not None:
        arguments["object_id"] = args.object_id
    result = _client(args).call_tool("sunny_call", arguments)
    if _json(args):
        _emit_json(result)
    else:
        _print(json.dumps(result.get("result"), ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_sunny_catalog(args: argparse.Namespace) -> int:
    arguments: dict[str, Any] = {}
    if args.session_id:
        arguments["session_id"] = args.session_id
    result = _client(args).call_tool("sunny_catalog", arguments)
    if _json(args):
        _emit_json(result)
        return EXIT_OK
    if not result.get("available", True):
        _print(f"SunnyNet Full SDK unavailable: {result.get('error', 'unknown error')}")
        return EXIT_ERROR
    _print(f"SunnyNet Full SDK {result.get('official_version')} (engine {result.get('engine_version')})")
    if result.get("script_supported") is not None:
        _print(f"Script support: {'yes' if result.get('script_supported') else 'no'}")
    for name, info in result.get("classes", {}).items():
        methods = info.get("methods", [])
        _print(f"  {name} {info.get('name')} ({len(methods)}): " + ", ".join(method["name"] for method in methods))
    for name, functions in result.get("modules", {}).items():
        _print(f"  module {name} ({len(functions)}): " + ", ".join(function["name"] for function in functions))
    _print("Use 'proxyloom sunny catalog --json' for signatures and docs; call methods with 'proxyloom sunny call'.")
    return EXIT_OK


def _cmd_ca_show(args: argparse.Namespace) -> int:
    info = _client(args).call_tool("ca_show", {})
    if _json(args):
        _emit_json(info)
    elif not info.get("exists"):
        _print(f"No ProxyLoom CA exists yet at {info.get('cert_path')}.")
        _print("Create it with: proxyloom ca init (service must be running)")
    else:
        _print(f"CA certificate: {info.get('cert_path')}")
        _print(f"CA private key: {info.get('key_path')}")
        _print(f"SHA-256 fingerprint: {info.get('fingerprint_sha256')}")
        _print("Trust this certificate only in environments where you intend to inspect HTTPS traffic.")
    return EXIT_OK


def _cmd_ca_init(args: argparse.Namespace) -> int:
    info = _client(args).call_tool("ca_init", {})
    if _json(args):
        _emit_json(info)
    else:
        _print(f"ProxyLoom CA is ready: {info.get('cert_path')}")
        _print(f"SHA-256 fingerprint: {info.get('fingerprint_sha256')}")
        _print("Trust this certificate only for local debugging, then remove it from trust stores when done.")
    return EXIT_OK


# ----------------------------------------------------------------------
# Legacy v1 foreground daemon (kept for old SDK / compatibility)
# ----------------------------------------------------------------------
def _legacy_settings_from_args(args: argparse.Namespace) -> Settings:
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


def _cmd_run(args: argparse.Namespace) -> int:
    """Legacy v1 foreground daemon. New deployments should use ``serve``."""
    settings = _legacy_settings_from_args(args)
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
            _print(f"ProxyLoom {__version__} legacy daemon is listening")
            _print(f"  Proxy URL : {server.proxy_url}")
            _print(f"  Control   : {server.control_url}")
            _print(f"  State dir : {settings.home}")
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
        _print(
            f"  client->server={format_size(flow.bytes_client_to_server)}  "
            f"server->client={format_size(flow.bytes_server_to_client)}"
        )
        if flow.error:
            _print(f"  error: {flow.error}")
        return
    _print(f"  Request headers ({len(flow.request_headers)}):")
    for name, value in flow.request_headers.items():
        _print(f"    {name}: {value}")
    _print_request_or_response_body(
        "Request", flow.request_body, flow.request_body_size, flow.request_body_truncated, flow.request_text
    )
    _print(f"  Response headers ({len(flow.response_headers)}):")
    for name, value in flow.response_headers.items():
        _print(f"    {name}: {value}")
    if flow.status is not None:
        _print_request_or_response_body(
            "Response", flow.response_body, flow.response_body_size, flow.response_body_truncated, flow.response_text
        )
    if flow.error:
        _print(f"  error: {flow.error}")


def _print_request_or_response_body(label: str, raw: bytes, total_size: int, truncated: bool, text: str) -> None:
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


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------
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
    except ToolError as exc:
        exit_code = EXIT_TIMEOUT if exc.code == "timeout" else EXIT_ERROR
        _report_tool_error(args, exc, exit_code)
        return exit_code
    except FlowWaitTimeout as exc:
        if _json(args):
            _emit_json({"error": {"code": "timeout", "message": str(exc)}}, stream=sys.stderr)
        else:
            print(f"error: {exc}", file=sys.stderr)
        return EXIT_TIMEOUT
    except KeyboardInterrupt:
        return 130
    except (CliError, ProxyLoomError, DaemonError, MitmUnavailableError, ValueError, OSError, RuntimeError) as exc:
        exit_code = exc.exit_code if isinstance(exc, CliError) else EXIT_ERROR
        _report_error(args, type(exc).__name__, str(exc), exit_code)
        return exit_code
    except BrokenPipeError:
        return EXIT_OK


def _report_tool_error(args: argparse.Namespace, exc: ToolError, exit_code: int) -> None:
    if _json(args):
        try:
            sys.stderr.write(json.dumps(exc.to_dict(), ensure_ascii=False) + "\n")
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
    else:
        print(f"error: {exc.message}", file=sys.stderr)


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
