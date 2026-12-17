"""Asyncio HTTP/1.1 forward proxy, CONNECT relay, and opt-in HTTPS interception."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import ssl
import time
from http import HTTPStatus
from typing import Any, Optional
from urllib.parse import urlsplit

from .ca import CertificateAuthority, MitmUnavailableError
from .config import Settings
from .httpio import (
    ProtocolError,
    Request,
    RequestError,
    ResponseHead,
    UpstreamError,
    read_request,
    read_response_body,
    read_response_head,
    response_has_body,
)
from .models import Flow
from .store import FlowStore
from .util import (
    HOP_BY_HOP_HEADERS,
    connection_tokens,
    headers_to_pairs,
    iso_time,
    merge_headers,
    normalize_headers,
)

logger = logging.getLogger("proxyloom.proxy")


class ReplayError(Exception):
    """A replay request could not be performed (bad id, truncated body, ...)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def reason_phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return ""


def parse_authority(authority: str, default_port: int) -> tuple[str, int]:
    """Parse ``host`` or ``host:port`` including bracketed IPv6 literals."""
    value = (authority or "").strip()
    if not value or any(ch in value for ch in "/?#@ \\\r\n\t"):
        raise ValueError("invalid host:port authority")
    parsed = urlsplit("//" + value)
    host = parsed.hostname
    if not host:
        raise ValueError("missing host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"invalid port in {authority!r}") from exc
    if port is None:
        port = default_port
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    return host, port


def _url_host(host: str) -> str:
    try:
        if ipaddress.ip_address(host).version == 6:
            return f"[{host}]"
    except ValueError:
        pass
    return host


def _canonical_url(scheme: str, host: str, port: int, path: str) -> tuple[str, str]:
    default_port = 443 if scheme == "https" else 80
    authority = _url_host(host) if port == default_port else f"{_url_host(host)}:{port}"
    url_path = path if path.startswith("/") else "/" + path
    return f"{scheme}://{authority}{url_path}", authority


class ProxyEngine:
    """Owns the listening socket, protocol handling, and flow recording."""

    def __init__(self, settings: Settings, store: FlowStore, log: Optional[logging.Logger] = None) -> None:
        self.settings = settings
        self.store = store
        self.log = log or logger
        self._server: Optional[asyncio.AbstractServer] = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False
        self.ca: Optional[CertificateAuthority] = None
        if settings.https:
            self.ca = CertificateAuthority(settings.home)
            self.ca.ensure()
        self._upstream_ssl = self._build_upstream_ssl_context()
        self.bound_port: Optional[int] = None

    def _build_upstream_ssl_context(self) -> ssl.SSLContext:
        context = ssl.create_default_context()
        if self.settings.upstream_ca_file is not None:
            context.load_verify_locations(cafile=str(self.settings.upstream_ca_file))
        if not self.settings.upstream_verify:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        context.set_alpn_protocols(["http/1.1"])
        return context

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> int:
        if self._server is not None:
            return int(self.bound_port or 0)
        self._server = await asyncio.start_server(
            self._on_client,
            host=self.settings.proxy_host,
            port=self.settings.proxy_port,
            limit=262144,
        )
        sockets = self._server.sockets or []
        self.bound_port = int(sockets[0].getsockname()[1]) if sockets else self.settings.proxy_port
        return self.bound_port

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        server = self._server
        self._server = None
        if server is not None:
            server.close()
            await server.wait_closed()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.store.close()

    def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle_client_safe(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------
    # Client dispatch
    # ------------------------------------------------------------------
    async def _handle_client_safe(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await self._handle_client(reader, writer)
        except RequestError as exc:
            await self._send_plain_error(writer, exc.status, exc.message)
        except asyncio.CancelledError:
            raise
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError) as exc:
            self.log.debug("client connection ended: %s", exc)
        except Exception:  # noqa: BLE001 - last-resort isolation between connections
            self.log.exception("unexpected proxy connection error")
            await self._send_plain_error(writer, 500, "internal proxy error")
        finally:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = await read_request(
            reader, writer, self.settings.timeout, self.settings.max_message_bytes
        )
        if request is None:
            return
        if request.method.upper() == "CONNECT":
            await self._handle_connect(request, reader, writer)
        else:
            await self._handle_plain(request, reader, writer)

    async def _handle_plain(
        self,
        request: Request,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        scheme_hint: str = "http",
        host_override: Optional[str] = None,
        port_override: Optional[int] = None,
        mitm: bool = False,
    ) -> Optional[Flow]:
        normalized = normalize_headers(request.headers)
        try:
            scheme, host, port, path, url = self._resolve_target(
                request, scheme_hint, host_override, port_override
            )
        except RequestError as exc:
            await self._send_plain_error(writer, exc.status, exc.message)
            return None

        wants_upgrade = bool(normalized.get("upgrade")) or "upgrade" in connection_tokens(normalized)
        if wants_upgrade:
            message = (
                "HTTP protocol upgrades (including WebSocket) are not supported by the capture proxy"
            )
            flow = Flow(
                kind="http",
                method=request.method,
                scheme=scheme,
                host=host,
                port=port,
                path=path,
                url=url,
                request_headers=normalized,
                request_body=request.body[: self.settings.max_body_bytes],
                request_body_size=len(request.body),
                request_body_truncated=len(request.body) > self.settings.max_body_bytes,
                error=message,
                mitm=mitm,
                started_at=iso_time(),
                duration_ms=0.0,
            )
            self.store.add(flow)
            await self._send_plain_error(writer, 501, message)
            return flow

        return await self._execute_http(
            method=request.method,
            scheme=scheme,
            host=host,
            port=port,
            path=path,
            url=url,
            req_headers_pairs=request.headers,
            req_body_full=request.body,
            req_total_size=len(request.body),
            req_truncated=False,
            client_writer=writer,
            mitm=mitm,
            replay_of=None,
            source="proxy",
            timeout=None,
        )

    def _resolve_target(
        self,
        request: Request,
        scheme_hint: str,
        host_override: Optional[str],
        port_override: Optional[int],
    ) -> tuple[str, str, int, str, str]:
        headers = normalize_headers(request.headers)
        target = request.target
        if host_override is not None and port_override is not None:
            scheme = scheme_hint
            host = host_override
            port = port_override
            if target.lower().startswith(("http://", "https://")):
                try:
                    parts = urlsplit(target)
                except ValueError as exc:
                    raise RequestError("invalid request URL", 400) from exc
                path = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
            else:
                if not target.startswith("/") and target != "*":
                    raise RequestError("unsupported request-target form", 400)
                path = target
        elif target.lower().startswith(("http://", "https://")):
            try:
                parts = urlsplit(target)
            except ValueError as exc:
                raise RequestError("invalid request URL", 400) from exc
            scheme = parts.scheme.lower()
            if scheme not in ("http", "https"):
                raise RequestError("only http and https URL schemes are supported", 400)
            if parts.username is not None or parts.password is not None:
                raise RequestError("userinfo in proxy request URLs is not supported", 400)
            if not parts.hostname:
                raise RequestError("proxy request URL has no host", 400)
            host = parts.hostname
            try:
                port = parts.port or (443 if scheme == "https" else 80)
            except ValueError as exc:
                raise RequestError("invalid port in request URL", 400) from exc
            if not 1 <= port <= 65535:
                raise RequestError("port must be between 1 and 65535", 400)
            path = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
        else:
            if not target.startswith("/") and target != "*":
                raise RequestError("unsupported request-target form", 400)
            scheme = scheme_hint
            default_port = 443 if scheme == "https" else 80
            host_header = headers.get("host", "")
            if not host_header:
                raise RequestError("origin-form request is missing a Host header", 400)
            try:
                host, port = parse_authority(host_header, default_port)
            except ValueError as exc:
                raise RequestError(str(exc), 400) from exc
            path = target
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in host) or not host:
            raise RequestError("invalid host", 400)
        url, _ = _canonical_url(scheme, host, port, path)
        return scheme, host, port, path, url

    # ------------------------------------------------------------------
    # CONNECT: opaque tunnel or opt-in TLS interception
    # ------------------------------------------------------------------
    async def _handle_connect(
        self, request: Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            host, port = parse_authority(request.target, 443)
        except ValueError as exc:
            await self._send_plain_error(writer, 400, str(exc))
            return
        if not self.settings.https:
            await self._relay_tunnel(host, port, reader, writer)
            return
        assert self.ca is not None
        try:
            context = await asyncio.to_thread(self.ca.server_context_for, host)
        except (MitmUnavailableError, ValueError, RuntimeError) as exc:
            await self._send_plain_error(writer, 502, f"HTTPS interception unavailable: {exc}")
            return

        started = time.perf_counter()
        started_at = iso_time()
        writer.write(b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: ProxyLoom\r\n\r\n")
        await writer.drain()
        try:
            await asyncio.wait_for(
                writer.start_tls(context, ssl_handshake_timeout=self.settings.timeout),
                timeout=self.settings.timeout + 1.0,
            )
        except (asyncio.TimeoutError, TimeoutError, ssl.SSLError, ConnectionError, OSError) as exc:
            self.log.debug("TLS handshake with client for %s failed: %s", host, exc)
            self.store.add(
                Flow(
                    kind="tunnel",
                    method="CONNECT",
                    scheme="tcp",
                    host=host,
                    port=port,
                    url=f"{host}:{port}",
                    path="",
                    status=200,
                    started_at=started_at,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    error=f"client TLS handshake failed: {type(exc).__name__}: {exc}",
                    rule="mitm",
                    mitm=True,
                )
            )
            return

        try:
            inner_request = await read_request(
                reader, writer, self.settings.timeout, self.settings.max_message_bytes
            )
            if inner_request is None:
                return
            if inner_request.method.upper() == "CONNECT":
                await self._send_plain_error(writer, 400, "nested CONNECT is not supported")
                return
            await self._handle_plain(
                inner_request,
                reader,
                writer,
                scheme_hint="https",
                host_override=host,
                port_override=port,
                mitm=True,
            )
        except RequestError as exc:
            await self._send_plain_error(writer, exc.status, exc.message)
        except ProtocolError as exc:
            await self._send_plain_error(writer, exc.status, exc.message)

    async def _relay_tunnel(
        self,
        host: str,
        port: int,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        started_at = iso_time()
        started = time.perf_counter()
        try:
            upstream_reader, upstream_writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, limit=262144), timeout=self.settings.timeout
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - convert to proxy error and flow
            status = 504 if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) else 502
            message = (
                "upstream connection timed out"
                if status == 504
                else f"upstream connection failed: {type(exc).__name__}: {exc}"
            )
            self.store.add(
                Flow(
                    kind="tunnel",
                    method="CONNECT",
                    scheme="tcp",
                    host=host,
                    port=port,
                    url=f"{host}:{port}",
                    path="",
                    status=None,
                    error=message,
                    started_at=started_at,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    rule="tunnel",
                )
            )
            await self._send_plain_error(client_writer, status, message)
            return

        counters = [0, 0]
        error: Optional[str] = None
        up_task: Optional[asyncio.Task[int]] = None
        down_task: Optional[asyncio.Task[int]] = None
        try:
            client_writer.write(
                b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: ProxyLoom\r\n\r\n"
            )
            await client_writer.drain()
            up_task = asyncio.create_task(
                self._pipe(client_reader, upstream_writer, counters, 0)
            )
            down_task = asyncio.create_task(
                self._pipe(upstream_reader, client_writer, counters, 1)
            )
            done, _ = await asyncio.wait({up_task, down_task}, return_when=asyncio.FIRST_COMPLETED)
            if down_task in done:
                await down_task
                if not up_task.done():
                    up_task.cancel()
                await asyncio.gather(up_task, return_exceptions=True)
            else:
                await up_task
                # A client half-close can precede the response; keep relaying
                # the upstream-to-client direction until the upstream closes.
                await down_task
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError) as exc:
            if not isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
                error = f"tunnel relay error: {type(exc).__name__}: {exc}"
            self.log.debug("CONNECT tunnel to %s:%s ended: %s", host, port, exc)
        finally:
            for task in (up_task, down_task):
                if task is not None and not task.done():
                    task.cancel()
            tasks = [task for task in (up_task, down_task) if task is not None]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            upstream_writer.close()
            with contextlib.suppress(Exception):
                await upstream_writer.wait_closed()
            self.store.add(
                Flow(
                    kind="tunnel",
                    method="CONNECT",
                    scheme="tcp",
                    host=host,
                    port=port,
                    url=f"{host}:{port}",
                    path="",
                    status=200,
                    started_at=started_at,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    error=error,
                    rule="tunnel",
                    bytes_client_to_server=counters[0],
                    bytes_server_to_client=counters[1],
                )
            )

    @staticmethod
    async def _pipe(
        source: asyncio.StreamReader,
        destination: asyncio.StreamWriter,
        counters: list[int],
        index: int,
    ) -> int:
        while True:
            data = await source.read(65536)
            if not data:
                break
            destination.write(data)
            await destination.drain()
            counters[index] += len(data)
        with contextlib.suppress(Exception):
            destination.write_eof()
        return counters[index]

    # ------------------------------------------------------------------
    # HTTP exchange
    # ------------------------------------------------------------------
    async def _execute_http(
        self,
        *,
        method: str,
        scheme: str,
        host: str,
        port: int,
        path: str,
        url: str,
        req_headers_pairs: list[tuple[str, str]],
        req_body_full: bytes,
        req_total_size: int,
        req_truncated: bool,
        client_writer: Optional[asyncio.StreamWriter],
        mitm: bool,
        replay_of: Optional[str],
        source: str,
        timeout: Optional[float],
    ) -> Flow:
        settings = self.settings
        started = time.perf_counter()
        headers_map = normalize_headers(req_headers_pairs)
        capture_limit = settings.max_body_bytes
        flow = Flow(
            kind="http",
            method=method,
            url=url,
            scheme=scheme,
            host=host,
            port=port,
            path=path,
            request_headers=headers_map,
            request_body=req_body_full[:capture_limit],
            request_body_size=req_total_size,
            request_body_truncated=req_truncated or len(req_body_full) > capture_limit,
            started_at=iso_time(),
            mitm=mitm,
            replay_of=replay_of,
            source=source,
            rule="capture-all",
        )
        effective_timeout = timeout if timeout is not None else settings.timeout
        upstream_writer: Optional[asyncio.StreamWriter] = None

        try:
            # Build the upstream request. Hop-by-hop headers are never forwarded.
            named_connection_tokens = connection_tokens(headers_map)
            drop = (HOP_BY_HOP_HEADERS | named_connection_tokens) - {"host"}
            drop = set(drop) | {"content-length", "host", "expect"}
            out_pairs: list[tuple[str, str]] = []
            original_host_header: Optional[str] = None
            for name, value in req_headers_pairs:
                lower = name.lower()
                if lower == "host" and original_host_header is None:
                    original_host_header = value
                if lower in drop:
                    continue
                if any(ch in value for ch in ("\r", "\n", "\x00")):
                    raise ReplayError(f"invalid newline in header {name!r}", 400)
                out_pairs.append((name, value))
            out_pairs.insert(0, ("Host", original_host_header or _canonical_url(scheme, host, port, "/")[1]))
            out_pairs.append(("Content-Length", str(len(req_body_full))))
            out_pairs.append(("Connection", "close"))
            if replay_of is not None:
                # A replay Flow records the headers actually sent upstream
                # (not the stale Content-Length/hop-by-hop headers inherited
                # from the original captured request).
                flow.request_headers = normalize_headers(out_pairs)

            target_path = path or "/"
            if any(ch in target_path for ch in ("\r", "\n", " ", "\x00")):
                raise ReplayError("invalid characters in request path", 400)
            request_bytes = (
                f"{method} {target_path} HTTP/1.1\r\n"
                + "".join(f"{name}: {value}\r\n" for name, value in out_pairs)
                + "\r\n"
            ).encode("iso-8859-1") + req_body_full

            ssl_context = self._upstream_ssl if scheme == "https" else None
            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(
                        host,
                        port,
                        ssl=ssl_context,
                        server_hostname=host if ssl_context is not None else None,
                        limit=262144,
                    ),
                    timeout=effective_timeout,
                )
                upstream_writer.write(request_bytes)
                await asyncio.wait_for(upstream_writer.drain(), timeout=effective_timeout)
                while True:
                    head = await read_response_head(upstream_reader, effective_timeout)
                    if 100 <= head.status < 200:
                        if head.status == 101:
                            raise UpstreamError(
                                "upstream tried to switch protocols; upgrades are not supported", 502
                            )
                        continue
                    break
                response_body = await read_response_body(
                    upstream_reader,
                    method,
                    head,
                    effective_timeout,
                    settings.max_message_bytes,
                )
            except asyncio.CancelledError:
                raise
            except ReplayError:
                raise
            except ProtocolError as exc:
                return await self._record_http_failure(flow, exc.message, exc.status, started, client_writer)
            except (asyncio.TimeoutError, TimeoutError):
                return await self._record_http_failure(
                    flow, "upstream request timed out", 504, started, client_writer
                )
            except (ConnectionError, OSError, ssl.SSLError, ValueError) as exc:
                return await self._record_http_failure(
                    flow,
                    f"upstream connection failed: {type(exc).__name__}: {exc}",
                    502,
                    started,
                    client_writer,
                )

            flow.status = head.status
            flow.response_headers = normalize_headers(head.headers)
            flow.response_body = response_body[:capture_limit]
            flow.response_body_size = len(response_body)
            flow.response_body_truncated = len(response_body) > capture_limit
            flow.duration_ms = (time.perf_counter() - started) * 1000
            self.store.add(flow)

            if client_writer is not None:
                client_writer.write(self._build_downstream_response(method, head, response_body, headers_map))
                await client_writer.drain()
            return flow
        finally:
            if upstream_writer is not None:
                with contextlib.suppress(Exception):
                    upstream_writer.close()
                with contextlib.suppress(Exception):
                    await upstream_writer.wait_closed()

    async def _record_http_failure(
        self,
        flow: Flow,
        message: str,
        status: int,
        started: float,
        client_writer: Optional[asyncio.StreamWriter],
    ) -> Flow:
        flow.error = message
        flow.status = None
        flow.duration_ms = (time.perf_counter() - started) * 1000
        self.store.add(flow)
        if client_writer is not None:
            await self._send_plain_error(client_writer, status, message)
        return flow

    @staticmethod
    def _build_downstream_response(
        method: str, head: ResponseHead, body: bytes, request_headers: dict[str, str]
    ) -> bytes:
        drop = (HOP_BY_HOP_HEADERS | connection_tokens(normalize_headers(head.headers))) - {
            "host"
        }
        drop = set(drop) | {"content-length"}
        out_headers: list[tuple[str, str]] = []
        original_content_length: Optional[str] = None
        for name, value in head.headers:
            lower = name.lower()
            if lower == "content-length":
                original_content_length = value
            if lower in drop:
                continue
            out_headers.append((name, value))
        if response_has_body(method, head.status):
            out_headers.append(("Content-Length", str(len(body))))
        elif method.upper() == "HEAD" and original_content_length is not None:
            out_headers.append(("Content-Length", original_content_length))
        elif head.status == 205:
            out_headers.append(("Content-Length", "0"))
        out_headers.append(("Connection", "close"))
        reason = head.reason or reason_phrase(head.status)
        wire = (
            f"HTTP/1.1 {head.status} {reason}\r\n"
            + "".join(f"{name}: {value}\r\n" for name, value in out_headers)
            + "\r\n"
        ).encode("iso-8859-1")
        if response_has_body(method, head.status):
            wire += body
        return wire

    @staticmethod
    async def _send_plain_error(
        writer: Optional[asyncio.StreamWriter], status: int, message: str
    ) -> None:
        if writer is None or writer.is_closing():
            return
        import json

        body = json.dumps(
            {"error": message, "status": status}, ensure_ascii=False
        ).encode("utf-8")
        reason = reason_phrase(status) or "Error"
        try:
            writer.write(
                (
                    f"HTTP/1.1 {status} {reason}\r\n"
                    "Content-Type: application/json; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n"
                    "Proxy-Agent: ProxyLoom\r\n"
                    "\r\n"
                ).encode("iso-8859-1")
                + body
            )
            await writer.drain()
        except (ConnectionError, OSError, RuntimeError):
            pass

    # ------------------------------------------------------------------
    # Replay
    # ------------------------------------------------------------------
    async def replay(
        self,
        flow_id: str,
        headers: Optional[dict[str, Optional[str]]] = None,
        body: Optional[bytes] = None,
        timeout: Optional[float] = None,
    ) -> Flow:
        original = self.store.get(flow_id)
        if original is None:
            raise ReplayError(f"flow not found: {flow_id}", 404)
        return await self.replay_flow(original, headers=headers, body=body, timeout=timeout)

    async def replay_flow(
        self,
        original: Flow,
        headers: Optional[dict[str, Optional[str]]] = None,
        body: Optional[bytes] = None,
        timeout: Optional[float] = None,
    ) -> Flow:
        """Replay any Flow (for example one loaded from an offline capture)."""
        if original.kind != "http":
            raise ReplayError("only HTTP flows can be replayed; tunnels are opaque", 400)
        if original.scheme not in ("http", "https"):
            raise ReplayError("flow has an unsupported scheme", 400)
        if body is None:
            if original.request_body_truncated:
                raise ReplayError(
                    "original request body was truncated by max_body_bytes; supply an explicit body override",
                    409,
                )
            replay_body = original.request_body
            total_size = original.request_body_size
        else:
            if not isinstance(body, (bytes, bytearray)):
                raise ReplayError("body override must be bytes", 400)
            replay_body = bytes(body)
            total_size = len(replay_body)
        if len(replay_body) > self.settings.max_message_bytes:
            raise ReplayError(
                f"replay body exceeds max_message_bytes ({self.settings.max_message_bytes})", 413
            )
        try:
            merged = merge_headers(original.request_headers, headers or {})
        except ValueError as exc:
            raise ReplayError(str(exc), 400) from exc
        pairs = headers_to_pairs(merged)
        for name, value in pairs:
            if any(ch in value for ch in ("\r", "\n", "\x00")):
                raise ReplayError(f"invalid newline in header {name!r}", 400)
        if not pairs or not any(name.lower() == "host" for name, _ in pairs):
            pairs.insert(0, ("Host", _canonical_url(original.scheme, original.host, original.port, "/")[1]))
        if timeout is not None and not (0.05 <= timeout <= 300):
            raise ReplayError("timeout must be between 0.05 and 300 seconds", 400)
        return await self._execute_http(
            method=original.method,
            scheme=original.scheme,
            host=original.host,
            port=original.port,
            path=original.path,
            url=original.url,
            req_headers_pairs=pairs,
            req_body_full=replay_body,
            req_total_size=total_size,
            req_truncated=False,
            client_writer=None,
            mitm=original.mitm,
            replay_of=original.id,
            source="replay",
            timeout=timeout,
        )
