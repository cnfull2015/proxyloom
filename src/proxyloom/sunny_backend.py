"""SunnyNet Full SDK backend integration.

This module lazily loads the vendored official SunnyNet Python SDK and Full
native library. It records every public callback category (HTTP request /
response / error, WebSocket/WSS connection and frames, TCP, UDP, script logs
and script code), supports synchronous holds for live mutation, and exposes a
generic bridge to the complete official Python API surface.
"""

from __future__ import annotations

import base64
import binascii
import ctypes
import inspect
import logging
import secrets
import socket
import threading
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional

from .sunny_store import SunnyEventStore
from .tool_specs import ToolError
from .util import normalize_headers, try_json

logger = logging.getLogger("proxyloom.sunny")

OFFICIAL_VERSION = "1.5.2"
OFFICIAL_RELEASE_URL = "https://github.com/qtgolang/SunnyNet/releases/tag/v1.5.2"

SUPPORTED_PROTOCOLS = ("http", "websocket", "wss", "tcp", "udp", "script")
HOLDABLE_PROTOCOLS = ("http", "websocket", "wss", "tcp", "udp")

WS_EVENT_NAMES = {1: "connection_success", 2: "send", 3: "receive", 4: "close"}
WS_MESSAGE_TYPES = {1: "text", 2: "binary", 8: "close", 9: "ping", 10: "pong", -1: "invalid"}
TCP_EVENT_NAMES = {0: "ok", 1: "send", 2: "receive", 3: "close", 4: "about"}
UDP_EVENT_NAMES = {1: "closed", 2: "send", 3: "receive"}


@dataclass
class _ObjectHandle:
    kind: str
    obj: Any


@lru_cache(maxsize=1)
def _load_sunny_sdk() -> dict[str, Any]:
    """Import the vendored official SDK lazily and cache module references."""
    import SunnyNet
    from SunnyNet import TCPTools, UDPTools, WebsocketTools, SunnyDLL, tools
    from SunnyNet.CertManager import CertManager
    from SunnyNet.Event import HTTPEvent, Request, Response, TCPEvent, UDPEvent, WebSocketEvent
    from SunnyNet.HTTPClient import SunnyHTTPClient
    from SunnyNet.Queue import Queue as SunnyQueue
    from SunnyNet.SunnyNet import SunnyNet as Engine, Version

    return {
        "package_file": getattr(SunnyNet, "__file__", ""),
        "engine_cls": Engine,
        "version": Version,
        "Request": Request,
        "Response": Response,
        "HTTPEvent": HTTPEvent,
        "WebSocketEvent": WebSocketEvent,
        "TCPEvent": TCPEvent,
        "UDPEvent": UDPEvent,
        "CertManager": CertManager,
        "HTTPClient": SunnyHTTPClient,
        "Queue": SunnyQueue,
        "TCPTools": TCPTools,
        "UDPTools": UDPTools,
        "WebsocketTools": WebsocketTools,
        "tools": tools,
        "SunnyDLL": SunnyDLL,
    }


def load_sunny_sdk() -> dict[str, Any]:
    try:
        return _load_sunny_sdk()
    except Exception as exc:  # noqa: BLE001 - ImportError/OSError from native loading
        raise ToolError(
            "sunny_unavailable",
            f"SunnyNet Full SDK could not be loaded: {type(exc).__name__}: {exc}. "
            "The Full native library is bundled for supported platforms (Windows x64 in this "
            "distribution). Alternatively set PROXYLOOM_SUNNY_LIBRARY to an official SunnyNet "
            f"Full SDK v{OFFICIAL_VERSION} library.",
        ) from exc


def sunny_sdk_status() -> dict[str, Any]:
    try:
        sdk = load_sunny_sdk()
        version = sdk["version"]()
        return {
            "available": True,
            "official_version": OFFICIAL_VERSION,
            "engine_version": version,
            "script_supported": None,
            "package_file": sdk["package_file"],
            "release_url": OFFICIAL_RELEASE_URL,
        }
    except ToolError as exc:
        return {
            "available": False,
            "official_version": OFFICIAL_VERSION,
            "engine_version": None,
            "script_supported": None,
            "error": exc.message,
            "release_url": OFFICIAL_RELEASE_URL,
        }


def _safe_call(fn: Callable[[], Any], default: Any = None) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - native SDK calls may fail depending on event state
        return default


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return _decode_bytes_text(bytes(value))
    return str(value)


def _decode_bytes_text(raw: bytes) -> str:
    if not raw:
        return ""
    text: Optional[str] = None
    for encoding in ("utf-8", "gbk"):
        try:
            text = raw.decode(encoding)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None:
        return ""
    if any(ord(ch) < 32 and ch not in "\r\n\t" for ch in text):
        return ""
    return text


def _parse_headers_raw(raw: Any) -> dict[str, str]:
    text = _as_text(raw)
    if not text:
        return {}
    pairs: list[tuple[str, str]] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        name = name.strip()
        if name and not name.startswith("HTTP/"):
            pairs.append((name.lower(), value.strip()))
    return normalize_headers(pairs)


def _body_fields(
    raw: bytes,
    max_body_bytes: int,
    *,
    text_override: Optional[str] = None,
) -> dict[str, Any]:
    size = len(raw)
    captured = raw[:max_body_bytes]
    truncated = size > max_body_bytes
    if text_override is not None:
        text = text_override
    else:
        text = _decode_bytes_text(captured)
    fields: dict[str, Any] = {
        "body_base64": base64.b64encode(captured).decode("ascii"),
        "body_size": size,
        "body_truncated": truncated,
        "body_text": text,
    }
    if not truncated:
        parsed = try_json(text) if text else None
        if parsed is not None:
            fields["body_json"] = parsed
    return fields


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class SunnySession:
    """One official SunnyNet Full engine instance integrated into ProxyLoom."""

    def __init__(
        self,
        session_id: str,
        root_home: Path,
        session_dir: Path,
        *,
        port: int = 0,
        install_cert: bool = False,
        set_ie_proxy: bool = False,
        random_ja3: bool = False,
        process_names: tuple[str, ...] = (),
        process_pids: tuple[int, ...] = (),
        process_all: bool = False,
        driver_mode: Optional[int] = None,
        script_code: Optional[str] = None,
        proxy_url: Optional[str] = None,
        proxy_timeout: int = 30,
        dns_server: Optional[str] = None,
        out_router_ip: Optional[str] = None,
        must_tcp: Optional[bool] = None,
        disable_tcp: bool = False,
        disable_udp: bool = False,
        hold_protocols: tuple[str, ...] = (),
        hold_timeout_ms: int = 5000,
        max_events: int = 5000,
        max_body_bytes: int = 1024 * 1024,
    ) -> None:
        self.session_id = session_id
        self.root_home = Path(root_home).resolve()
        self.session_dir = Path(session_dir).resolve()
        self.requested_port = int(port)
        self.port = int(port) if int(port) > 0 else _free_loopback_port()
        self.pkgs = load_sunny_sdk()
        self.engine_version = _safe_call(self.pkgs["version"], "") or ""
        self.engine = self.pkgs["engine_cls"]()
        self.script_supported = bool(_safe_call(self.engine.is_script_code_supported, False))
        self.last_script_code: Optional[str] = None
        self.script_result: Optional[str] = None
        self._created_at = None
        from .util import iso_time

        self.created_at = iso_time()
        self._running = False
        self._stopped = False
        self._drive_opened = False
        self._ie_proxy_set = False
        self._lock = threading.RLock()
        self._holds: dict[str, threading.Event] = {}
        self._event_objects: "OrderedDict[str, tuple[dict[str, Any], Any]]" = OrderedDict()
        self._objects: dict[str, _ObjectHandle] = {}
        self._event_store = SunnyEventStore(self.session_dir, max_events=max_events, journal_path=self.session_dir / "sunny_events.ndjson")
        self._max_body_bytes = int(max_body_bytes)
        self._max_events = int(max_events)
        self.hold_protocols = {p.lower() for p in hold_protocols}
        self.hold_timeout_ms = int(hold_timeout_ms)
        self.options = {
            "port": self.port,
            "install_cert": bool(install_cert),
            "set_ie_proxy": bool(set_ie_proxy),
            "random_ja3": bool(random_ja3),
            "process_names": list(process_names),
            "process_pids": [int(pid) for pid in process_pids],
            "process_all": bool(process_all),
            "driver_mode": driver_mode,
            "proxy_timeout": int(proxy_timeout),
            "proxy_url_configured": bool(proxy_url),
            "dns_server": dns_server,
            "out_router_ip": out_router_ip,
            "must_tcp": must_tcp,
            "disable_tcp": bool(disable_tcp),
            "disable_udp": bool(disable_udp),
            "hold_protocols": sorted(self.hold_protocols),
            "hold_timeout_ms": self.hold_timeout_ms,
            "max_events": self._max_events,
            "max_body_bytes": self._max_body_bytes,
        }
        self._init_options = {
            "install_cert": bool(install_cert),
            "set_ie_proxy": bool(set_ie_proxy),
            "random_ja3": bool(random_ja3),
            "process_names": tuple(process_names),
            "process_pids": tuple(int(pid) for pid in process_pids),
            "process_all": bool(process_all),
            "driver_mode": driver_mode,
            "script_code": script_code,
            "proxy_url": proxy_url,
            "proxy_timeout": int(proxy_timeout),
            "dns_server": dns_server,
            "out_router_ip": out_router_ip,
            "must_tcp": must_tcp,
            "disable_tcp": bool(disable_tcp),
            "disable_udp": bool(disable_udp),
        }
        self.engine.set_port(self.port)

        # Official SDK validates callback signatures carefully. Plain nested
        # functions with no annotations and exactly one positional parameter
        # pass for all six callback types.
        def http_callback(conn):
            self._on_http(conn)

        def tcp_callback(conn):
            self._on_tcp(conn)

        def websocket_callback(conn):
            self._on_websocket(conn)

        def udp_callback(conn):
            self._on_udp(conn)

        def script_log_callback(text):
            self._on_script_log(text)

        def script_code_callback(code):
            self._on_script_code(code)

        self.engine.set_callback(
            http_callback,
            tcp_callback,
            websocket_callback,
            udp_callback,
            script_log_callback,
            script_code_callback,
        )

    @property
    def event_store(self) -> SunnyEventStore:
        return self._event_store

    @property
    def running(self) -> bool:
        return self._running

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> "SunnySession":
        if self._running:
            return self
        if self._stopped:
            raise ToolError("sunny_session_closed", f"Sunny session {self.session_id} is closed")
        opts = self._init_options
        try:
            if opts["random_ja3"]:
                _safe_call(lambda: self.engine.random_ja3(True))
            if opts["install_cert"]:
                installed = _safe_call(lambda: self.engine.install_cert_to_system(), False)
                if not installed:
                    raise ToolError("sunny_cert_failed", "SunnyNet could not install its certificate into the system trust store (administrator permission may be required)")
            if not self.engine.start():
                raise ToolError("sunny_start_failed", f"SunnyNet failed to start: {self.engine.error() or 'unknown error'}")
            self._running = True
            if opts["set_ie_proxy"]:
                self.engine.set_ie_proxy()
                self._ie_proxy_set = True
            if opts["dns_server"]:
                self.engine.set_dns_server(opts["dns_server"])
            if opts["out_router_ip"]:
                self.engine.set_OutRouterIP(opts["out_router_ip"])
            if opts["must_tcp"] is not None:
                self.engine.must_tcp(bool(opts["must_tcp"]))
            if opts["disable_tcp"]:
                self.engine.disable_tcp(True)
            if opts["disable_udp"]:
                self.engine.disable_udp(True)
            if opts["proxy_url"]:
                if not self.engine.set_proxy(opts["proxy_url"], int(opts["proxy_timeout"])):
                    raise ToolError("sunny_config_failed", "SunnyNet rejected the configured upstream proxy_url")
            need_drive = opts["driver_mode"] is not None or bool(opts["process_names"]) or bool(opts["process_pids"]) or opts["process_all"]
            if need_drive:
                mode = opts["driver_mode"] if opts["driver_mode"] is not None else 0
                if not self.engine.open_drive(mode):
                    raise ToolError(
                        "sunny_driver_failed",
                        f"SunnyNet open_drive({mode}) failed (administrator/Windows driver may be required): {self.engine.error() or 'unknown error'}",
                    )
                self._drive_opened = True
                if opts["process_all"]:
                    self.engine.process_all(True, False)
                for name in opts["process_names"]:
                    self.engine.process_add_name(name)
                for pid in opts["process_pids"]:
                    self.engine.process_add_pid(int(pid))
            self.script_supported = bool(_safe_call(self.engine.is_script_code_supported, False))
            if opts["script_code"] is not None:
                self.set_script(opts["script_code"])
            return self
        except BaseException:
            self._running = False
            self._rollback_start()
            raise

    def _rollback_start(self) -> None:
        self._release_all_holds()
        if self._drive_opened:
            _safe_call(self.engine.un_drive)
            self._drive_opened = False
        if self._ie_proxy_set:
            _safe_call(self.engine.cancel_ie_proxy)
            self._ie_proxy_set = False
        _safe_call(self.engine.stop)

    def stop(self) -> None:
        if self._stopped:
            return
        self._release_all_holds()
        if self._running:
            if self._drive_opened:
                _safe_call(self.engine.un_drive)
                self._drive_opened = False
            if self._ie_proxy_set:
                _safe_call(self.engine.cancel_ie_proxy)
                self._ie_proxy_set = False
            _safe_call(self.engine.stop)
        self._running = False
        self._stopped = True
        self._release_all_objects()
        self._event_store.close()

    def _release_all_objects(self) -> None:
        with self._lock:
            objects = list(self._objects.items())
            self._objects.clear()
        for object_id, handle in objects:
            self._release_handle(object_id, handle)

    def _release_handle(self, object_id: str, handle: _ObjectHandle) -> None:
        try:
            if handle.kind == "queue":
                handle.obj.release()
            elif handle.kind == "cert_manager":
                ctx = handle.obj.context()
                self.pkgs["SunnyDLL"].DLLSunny.RemoveCertificate(ctx)
            elif handle.kind == "http_client":
                ctx = getattr(handle.obj, "_SunnyHTTPClient__client_context", None)
                if ctx:
                    self.pkgs["SunnyDLL"].DLLSunny.RemoveHTTPClient(ctx)
        except Exception:  # noqa: BLE001
            logger.debug("Sunny object release failed for %s", object_id, exc_info=True)

    # ------------------------------------------------------------------
    # Event snapshot helpers
    # ------------------------------------------------------------------
    def _base_event(self, protocol: str, event_type: str, event_code: int, conn: Any) -> dict[str, Any]:
        event: dict[str, Any] = {
            "protocol": protocol,
            "event_type": event_type,
            "event_code": int(event_code),
            "pid": _safe_call(conn.get_pid, 0),
            "theology_id": _safe_call(conn.get_theology_id),
            "message_id": _safe_call(conn.get_message_id),
            "context": _safe_call(conn.get_sunny_net_context),
        }
        return event

    def _should_hold(self, protocol: str) -> bool:
        protocols = self.hold_protocols
        if protocol in protocols:
            return True
        return protocol == "wss" and "websocket" in protocols

    def _record_event(self, event: dict[str, Any], conn: Any = None) -> str:
        hold = self._should_hold(str(event.get("protocol", "")).lower())
        gate: Optional[threading.Event] = None
        if hold:
            gate = threading.Event()
            event["held"] = True
            event["released"] = False
            event["hold_expired"] = False
        else:
            event["held"] = False
            event["released"] = None

        def on_registered(event_id: str) -> None:
            with self._lock:
                if conn is not None:
                    self._event_objects[event_id] = (event, conn)
                    while len(self._event_objects) > max(self._max_events, 100):
                        oldest = next(iter(self._event_objects))
                        if oldest in self._holds:
                            break
                        self._event_objects.popitem(last=False)
                if gate is not None:
                    self._holds[event_id] = gate

        stored = self._event_store.add(event, on_registered=on_registered, write_journal=(gate is None))
        if gate is not None:
            timed_out = not gate.wait(self.hold_timeout_ms / 1000.0)
            with self._lock:
                self._holds.pop(stored["id"], None)
            self._event_store.update(
                stored["id"], held=True, released=True, hold_expired=bool(timed_out)
            )
            self._event_store.append_journal(stored)
        return str(stored["id"])

    def _snapshot_request(self, conn: Any) -> dict[str, Any]:
        request = conn.get_request()
        raw_body = _safe_call(lambda: bytes(request.body()), b"") or b""
        headers_raw = _safe_call(request.get_headers, "") or ""
        body = _body_fields(raw_body, self._max_body_bytes)
        return {
            "headers": _parse_headers_raw(headers_raw),
            "headers_raw": _as_text(headers_raw),
            "cookies": _as_text(_safe_call(request.get_cookies, "")),
            **body,
        }

    def _snapshot_response(self, conn: Any) -> dict[str, Any]:
        response = conn.get_response()
        raw_body = _safe_call(lambda: bytes(response.body()), b"") or b""
        auto_body = _safe_call(lambda: bytes(response.body_auto()), raw_body) or raw_body
        text = _decode_bytes_text(auto_body)
        headers_raw = _safe_call(response.get_all_header, "") or ""
        status = _safe_call(response.get_status_code, 0) or 0
        if isinstance(status, int) and status > 1000:
            status = -1
        return {
            "status": int(status) if isinstance(status, int) else 0,
            "headers": _parse_headers_raw(headers_raw),
            "headers_raw": _as_text(headers_raw),
            **_body_fields(raw_body, self._max_body_bytes, text_override=text),
        }

    def _on_http(self, conn: Any) -> None:
        try:
            event_code = _safe_call(conn.get_event_type, 0) or 0
            method = _as_text(_safe_call(conn.get_method, ""))
            url = _as_text(_safe_call(conn.get_url, ""))
            if event_code == 1:
                event = self._base_event("http", "request", event_code, conn)
                event.update(method=method, url=url, client_ip=_as_text(_safe_call(conn.get_client_ip, "")), user=_as_text(_safe_call(conn.get_user, "")))
                request_snapshot = _safe_call(lambda: self._snapshot_request(conn), None)
                if request_snapshot is not None:
                    event["request"] = request_snapshot
                    event["size"] = request_snapshot.get("body_size", 0)
                self._record_event(event, conn)
            elif event_code == 2:
                event = self._base_event("http", "response", event_code, conn)
                event.update(method=method, url=url, client_ip=_as_text(_safe_call(conn.get_client_ip, "")), user=_as_text(_safe_call(conn.get_user, "")))
                request_snapshot = _safe_call(lambda: self._snapshot_request(conn), None)
                response_snapshot = _safe_call(lambda: self._snapshot_response(conn), None)
                if request_snapshot is not None:
                    event["request"] = request_snapshot
                if response_snapshot is not None:
                    event["response"] = response_snapshot
                    event["status"] = response_snapshot.get("status")
                    event["size"] = response_snapshot.get("body_size", 0)
                self._record_event(event, conn)
            else:
                event = self._base_event("http", "error", event_code, conn)
                event.update(method=method, url=url, error=_as_text(_safe_call(conn.get_error, "")), user=_as_text(_safe_call(conn.get_user, "")))
                request_snapshot = _safe_call(lambda: self._snapshot_request(conn), None)
                if request_snapshot is not None:
                    event["request"] = request_snapshot
                self._record_event(event, conn)
        except Exception:  # noqa: BLE001 - never propagate through native callback boundary
            logger.exception("Sunny HTTP callback snapshot failed")

    def _on_websocket(self, conn: Any) -> None:
        try:
            event_code = _safe_call(conn.get_event_type, 0) or 0
            url = _as_text(_safe_call(conn.get_url, ""))
            # Sunny v1.5.2 reports WebSocket-over-TLS URLs as https://...;
            # an absolute wss:// URL can also reach this callback.
            protocol = "wss" if url.lower().startswith(("wss:", "https:")) else "websocket"
            event = self._base_event(protocol, WS_EVENT_NAMES.get(event_code, f"event_{event_code}"), event_code, conn)
            event.update(
                method=_as_text(_safe_call(conn.get_method, "")),
                url=url,
                secure=(protocol == "wss"),
                user=_as_text(_safe_call(conn.get_user, "")),
            )
            msg_code = _safe_call(conn.get_message_type, None)
            if isinstance(msg_code, int):
                if msg_code in WS_MESSAGE_TYPES:
                    event["message_type_code"] = msg_code
                    event["message_type"] = WS_MESSAGE_TYPES[msg_code]
                elif event_code in (2, 3):
                    # Only send/receive frames depend on a message type.
                    event["message_type_code"] = msg_code
                    event["message_type"] = "invalid"
            raw = _safe_call(lambda: bytes(conn.get_body()), b"") or b""
            captured = raw[: self._max_body_bytes]
            event.update(
                data_base64=base64.b64encode(captured).decode("ascii"),
                data_size=len(raw),
                data_truncated=len(raw) > self._max_body_bytes,
                data_text=_decode_bytes_text(captured),
                size=len(raw),
            )
            headers_raw = _safe_call(conn.get_headers, "") or ""
            if headers_raw:
                event["headers"] = _parse_headers_raw(headers_raw)
                event["headers_raw"] = _as_text(headers_raw)
                event["cookies"] = _as_text(_safe_call(conn.get_cookies, ""))
            self._record_event(event, conn)
        except Exception:  # noqa: BLE001
            logger.exception("Sunny WebSocket callback snapshot failed")

    def _on_tcp(self, conn: Any) -> None:
        try:
            event_code = _safe_call(conn.get_event_type, 0) or 0
            event = self._base_event("tcp", TCP_EVENT_NAMES.get(event_code, f"event_{event_code}"), event_code, conn)
            event.update(
                local_addr=_as_text(_safe_call(conn.get_local_addr, "")),
                remote_addr=_as_text(_safe_call(conn.get_remote_addr, "")),
                user=_as_text(_safe_call(conn.get_user, "")),
            )
            raw = _safe_call(lambda: bytes(conn.get_body()), b"") or b""
            captured = raw[: self._max_body_bytes]
            event.update(
                data_base64=base64.b64encode(captured).decode("ascii"),
                data_size=len(raw),
                data_truncated=len(raw) > self._max_body_bytes,
                data_text=_decode_bytes_text(captured),
                size=len(raw),
            )
            self._record_event(event, conn)
        except Exception:  # noqa: BLE001
            logger.exception("Sunny TCP callback snapshot failed")

    def _on_udp(self, conn: Any) -> None:
        try:
            event_code = _safe_call(conn.get_event_type, 0) or 0
            event = self._base_event("udp", UDP_EVENT_NAMES.get(event_code, f"event_{event_code}"), event_code, conn)
            event.update(
                local_addr=_as_text(_safe_call(conn.get_local_addr, "")),
                remote_addr=_as_text(_safe_call(conn.get_remote_addr, "")),
            )
            raw = _safe_call(lambda: bytes(conn.get_body()), b"") or b""
            captured = raw[: self._max_body_bytes]
            event.update(
                data_base64=base64.b64encode(captured).decode("ascii"),
                data_size=len(raw),
                data_truncated=len(raw) > self._max_body_bytes,
                data_text=_decode_bytes_text(captured),
                size=len(raw),
            )
            self._record_event(event, conn)
        except Exception:  # noqa: BLE001
            logger.exception("Sunny UDP callback snapshot failed")

    def _on_script_log(self, text: Any) -> None:
        try:
            message = _as_text(text)
            self._record_event(
                {"protocol": "script", "event_type": "log", "event_code": 0, "script": message, "size": len(message)}
            )
        except Exception:  # noqa: BLE001
            logger.exception("Sunny script log callback failed")

    def _on_script_code(self, code: Any) -> None:
        try:
            script = _as_text(code)
            self.last_script_code = script
            self._record_event(
                {"protocol": "script", "event_type": "code", "event_code": 0, "script": script, "size": len(script)}
            )
        except Exception:  # noqa: BLE001
            logger.exception("Sunny script code callback failed")

    # ------------------------------------------------------------------
    # Holds and script control
    # ------------------------------------------------------------------
    def _release_all_holds(self) -> None:
        with self._lock:
            gates = list(self._holds.values())
            self._holds.clear()
        for gate in gates:
            gate.set()

    def release_event(self, event_id: str) -> dict[str, Any]:
        with self._lock:
            gate = self._holds.pop(event_id, None)
        if gate is not None:
            gate.set()
            return {"event_id": event_id, "was_held": True, "released": True}
        event = self._event_store.get(event_id)
        if event is None:
            raise ToolError("event_not_found", f"Sunny event not found: {event_id}")
        if event.get("held") and not event.get("released"):
            # Registered race fallback: no gate means it has already been released.
            return {"event_id": event_id, "was_held": False, "released": False, "reason": "not_held"}
        return {
            "event_id": event_id,
            "was_held": False,
            "released": False,
            "reason": "expired" if event.get("hold_expired") else "not_held",
        }

    def set_script(self, code: str, page: Optional[str] = None) -> dict[str, Any]:
        if not self._running:
            raise ToolError("sunny_not_running", f"Sunny session {self.session_id} is not running")
        if not self.script_supported:
            raise ToolError("sunny_script_unsupported", "The loaded SunnyNet library does not support script editing (Mini SDK)")
        if page is not None:
            page_result = self.engine.set_script_page(page)
        else:
            page_result = None
        result = self.engine.set_script_code(code)
        self.last_script_code = code
        self.script_result = result
        self._record_event(
            {"protocol": "script", "event_type": "set", "event_code": 0, "script": code, "result": result, "size": len(code)}
        )
        return {
            "session_id": self.session_id,
            "supported": True,
            "message": _as_text(result),
            "page_result": page_result,
            "code_size": len(code.encode("utf-8", errors="replace")),
        }

    # ------------------------------------------------------------------
    # Generic official API bridge
    # ------------------------------------------------------------------
    def _require_engine_method(self, method: str) -> Callable[..., Any]:
        if not isinstance(method, str) or not method or method.startswith("_"):
            raise ToolError("invalid_arguments", "method must be a public SunnyNet method name")
        if method == "set_callback":
            raise ToolError(
                "invalid_arguments",
                "set_callback is managed internally by ProxyLoom; use sunny_events_list / sunny_call event actions instead",
            )
        fn = getattr(self.engine, method, None)
        if not callable(fn):
            raise ToolError("invalid_arguments", f"unknown SunnyNet session method: {method}")
        return fn

    def _convert_arg(self, value: Any) -> Any:
        if isinstance(value, dict):
            keys = set(value.keys())
            result_metadata = {"size", "text"}
            if "$bytes_text" in keys and keys <= ({"$bytes_text"} | result_metadata):
                return str(value["$bytes_text"]).encode("utf-8")
            if "$bytes_base64" in keys and keys <= ({"$bytes_base64"} | result_metadata):
                try:
                    return base64.b64decode(str(value["$bytes_base64"]).encode("ascii"), validate=True)
                except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
                    raise ToolError("invalid_arguments", "$bytes_base64 is not valid base64") from exc
            if set(value.keys()) == {"$object_id"}:
                return self._get_object(str(value["$object_id"])).obj
            return {str(key): self._convert_arg(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._convert_arg(item) for item in value]
        return value

    def _json_safe(self, value: Any) -> Any:
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        if isinstance(value, ctypes._SimpleCData):
            return self._json_safe(value.value)
        if isinstance(value, ctypes._Pointer):
            if not value:
                return None
            return int(ctypes.cast(value, ctypes.c_void_p).value or 0)
        if isinstance(value, (bytes, bytearray)):
            raw = bytes(value)
            return {
                "$bytes_base64": base64.b64encode(raw).decode("ascii"),
                "size": len(raw),
                "text": _decode_bytes_text(raw[: self._max_body_bytes]),
            }
        if isinstance(value, (list, tuple, set)):
            return [self._json_safe(item) for item in value]
        if isinstance(value, dict):
            return {str(key): self._json_safe(item) for key, item in value.items()}
        return str(value)

    def _get_object(self, object_id: str) -> _ObjectHandle:
        with self._lock:
            handle = self._objects.get(object_id)
        if handle is None:
            raise ToolError("object_not_found", f"Sunny SDK object not found: {object_id}")
        return handle

    def create_object(self, kind: str, identifier: Optional[str] = None) -> dict[str, Any]:
        sdk = self.pkgs
        if kind == "cert_manager":
            obj = sdk["CertManager"]()
        elif kind == "http_client":
            obj = sdk["HTTPClient"]()
        elif kind == "queue":
            if not identifier:
                raise ToolError("invalid_arguments", "identifier is required when creating a Sunny Queue object")
            obj = sdk["Queue"](str(identifier))
        else:
            raise ToolError("invalid_arguments", f"unsupported Sunny object kind: {kind}")
        object_id = "so_" + secrets.token_hex(4)
        with self._lock:
            self._objects[object_id] = _ObjectHandle(kind=kind, obj=obj)
        return {"object_id": object_id, "kind": kind, "session_id": self.session_id}

    def release_object(self, object_id: str) -> dict[str, Any]:
        with self._lock:
            handle = self._objects.pop(object_id, None)
        if handle is None:
            raise ToolError("object_not_found", f"Sunny SDK object not found: {object_id}")
        self._release_handle(object_id, handle)
        return {"object_id": object_id, "released": True}

    def call_session(self, method: str, args: list[Any]) -> Any:
        if method == "start":
            self.start()
            return True
        if method == "stop":
            self.stop()
            return None
        fn = self._require_engine_method(method)
        converted = [self._convert_arg(item) for item in args]
        try:
            return self._json_safe(fn(*converted))
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolError("sunny_call_failed", f"SunnyNet session method {method} failed: {type(exc).__name__}: {exc}") from exc

    def call_module(self, target: str, method: str, args: list[Any]) -> Any:
        modules = {
            "tcp_tools": self.pkgs["TCPTools"],
            "udp_tools": self.pkgs["UDPTools"],
            "websocket_tools": self.pkgs["WebsocketTools"],
            "tools": self.pkgs["tools"],
        }
        module = modules.get(target)
        if module is None:
            raise ToolError("invalid_arguments", f"unknown Sunny utility module: {target}")
        if not isinstance(method, str) or not method or method.startswith("_"):
            raise ToolError("invalid_arguments", "method must be a public function name")
        fn = getattr(module, method, None)
        if not callable(fn):
            raise ToolError("invalid_arguments", f"unknown SunnyNet utility function: {target}.{method}")
        converted = [self._convert_arg(item) for item in args]
        try:
            return self._json_safe(fn(*converted))
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolError("sunny_call_failed", f"SunnyNet utility {target}.{method} failed: {type(exc).__name__}: {exc}") from exc

    def call_object(self, object_id: str, method: str, args: list[Any]) -> Any:
        handle = self._get_object(object_id)
        if not isinstance(method, str) or not method or method.startswith("_"):
            raise ToolError("invalid_arguments", "method must be a public SDK object method name")
        fn = getattr(handle.obj, method, None)
        if not callable(fn):
            raise ToolError("invalid_arguments", f"unknown method {method} for Sunny object kind {handle.kind}")
        converted = [self._convert_arg(item) for item in args]
        try:
            return self._json_safe(fn(*converted))
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolError("sunny_call_failed", f"SunnyNet object method {method} failed: {type(exc).__name__}: {exc}") from exc

    def call_event(self, event_id: str, object_name: str, method: str, args: list[Any]) -> Any:
        with self._lock:
            record = self._event_objects.get(event_id)
        if record is None:
            event = self._event_store.get(event_id)
            if event is None:
                raise ToolError("event_not_found", f"Sunny event not found: {event_id}")
            raise ToolError("event_object_unavailable", f"Sunny event {event_id} has no live native object (script events do not expose one)")
        event, conn = record
        protocol = str(event.get("protocol", ""))
        try:
            if protocol == "http":
                if object_name == "request":
                    obj: Any = conn.get_request()
                elif object_name == "response":
                    obj = conn.get_response()
                elif object_name == "event":
                    obj = conn
                else:
                    raise ToolError("invalid_arguments", "object must be event, request, or response for HTTP events")
            else:
                if object_name not in ("event", "request", "response"):
                    raise ToolError("invalid_arguments", "object must be event, request, or response")
                obj = conn
            if not isinstance(method, str) or not method or method.startswith("_"):
                raise ToolError("invalid_arguments", "method must be a public SDK event method name")
            fn = getattr(obj, method, None)
            if not callable(fn):
                raise ToolError("invalid_arguments", f"unknown method {method} for Sunny {protocol} event {object_name}")
            converted = [self._convert_arg(item) for item in args]
            return self._json_safe(fn(*converted))
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolError("sunny_call_failed", f"SunnyNet event method {method} failed: {type(exc).__name__}: {exc}") from exc

    def catalog(self) -> dict[str, Any]:
        return _build_catalog(self.pkgs, self.engine_version, self.script_supported)

    def to_info(self, *, active: bool = False) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "backend": "sunny",
            "engine": "sunny_full",
            "active": active,
            "running": self._running,
            "host": "127.0.0.1",
            "port": self.port,
            "proxy_url": f"http://127.0.0.1:{self.port}",
            "sdk_version": OFFICIAL_VERSION,
            "engine_version": self.engine_version,
            "script_supported": self.script_supported,
            "last_script_code": self.last_script_code,
            "created_at": self.created_at,
            "journal_path": self._event_store.stats()["journal_path"],
            "events": self._event_store.stats(),
            "options": self.options,
            "error": _as_text(_safe_call(self.engine.error, "")) if self._running else "",
        }


def _build_catalog(sdk: dict[str, Any], engine_version: str, script_supported: Optional[bool]) -> dict[str, Any]:
        classes = {
            "session": sdk["engine_cls"],
            "request": sdk["Request"],
            "response": sdk["Response"],
            "http_event": sdk["HTTPEvent"],
            "websocket_event": sdk["WebSocketEvent"],
            "tcp_event": sdk["TCPEvent"],
            "udp_event": sdk["UDPEvent"],
            "cert_manager": sdk["CertManager"],
            "http_client": sdk["HTTPClient"],
            "queue": sdk["Queue"],
        }
        modules = {
            "tcp_tools": sdk["TCPTools"],
            "udp_tools": sdk["UDPTools"],
            "websocket_tools": sdk["WebsocketTools"],
            "tools": sdk["tools"],
        }
        return {
            "official_version": OFFICIAL_VERSION,
            "engine_version": engine_version,
            "script_supported": script_supported,
            "release_url": OFFICIAL_RELEASE_URL,
            "classes": {name: _describe_class(cls) for name, cls in classes.items()},
            "modules": {name: _describe_module(mod) for name, mod in modules.items()},
            "call_targets": {
                "session": "sunny_call target=session (methods of SunnyNet engine; start/stop route through ProxyLoom lifecycle)",
                "event": "sunny_call target=event event_id=... object=event|request|response",
                "object": "sunny_object_create then sunny_call target=object object_id=...",
                "tools": "tcp_tools | udp_tools | websocket_tools | tools",
            },
            "events": {
                "protocols": list(SUPPORTED_PROTOCOLS),
                "http": ["request", "response", "error"],
                "websocket": ["connection_success", "send", "receive", "close"],
                "wss": ["connection_success", "send", "receive", "close"],
                "ws_message_types": list(WS_MESSAGE_TYPES.values()),
                "tcp": list(TCP_EVENT_NAMES.values()),
                "udp": list(UDP_EVENT_NAMES.values()),
                "script": ["log", "code", "set"],
            },
            "value_tags": {
                "$bytes_text": "encode a UTF-8 string to bytes for generic calls",
                "$bytes_base64": "decode base64 to bytes for generic calls",
                "$object_id": "pass a Sunny object created by sunny_object_create",
            },
            "notes": [
                "sunny_call covers every public method listed above; callbacks themselves are owned by ProxyLoom and cannot be replaced via set_callback.",
                "HTTP request/response mutation methods only take effect while the native callback is held: use hold_protocols http + sunny_event_release, or use the Full script engine (sunny_script_set).",
                "TCP/UDP/WebSocket active send/close helpers can be called outside callbacks using captured theology_id values (see TCPTools/UDPTools/WebsocketTools).",
                "SunnyNet Full is native software under the MIT License; see src/SunnyNet/LICENSE and PROXYLOOM_VENDOR.md.",
            ],
        }


def static_catalog() -> dict[str, Any]:
    """SDK catalog without creating an engine/session (may report unavailable)."""
    try:
        sdk = load_sunny_sdk()
    except ToolError as exc:
        return {
            "official_version": OFFICIAL_VERSION,
            "engine_version": None,
            "script_supported": None,
            "available": False,
            "error": exc.message,
            "release_url": OFFICIAL_RELEASE_URL,
        }
    version = _safe_call(sdk["version"], "") or ""
    catalog = _build_catalog(sdk, version, None)
    catalog["available"] = True
    return catalog


def _describe_class(cls: type) -> dict[str, Any]:
    methods: list[dict[str, Any]] = []
    for name, member in inspect.getmembers(cls, predicate=inspect.isfunction):
        if name.startswith("_"):
            continue
        methods.append({"name": name, **_signature_info(member, drop_self=True)})
    return {"name": cls.__name__, "methods": methods}


def _describe_module(module: Any) -> list[dict[str, Any]]:
    functions: list[dict[str, Any]] = []
    for name, member in inspect.getmembers(module, predicate=inspect.isfunction):
        if name.startswith("_") or member.__module__ != module.__name__:
            continue
        functions.append({"name": name, **_signature_info(member, drop_self=False)})
    return functions


def _signature_info(fn: Callable[..., Any], *, drop_self: bool) -> dict[str, Any]:
    try:
        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
        if drop_self and params and params[0].name == "self":
            params = params[1:]
        signature = "(" + ", ".join(str(p) for p in params) + ")"
    except (TypeError, ValueError):
        signature = "(...)"
    doc = inspect.getdoc(fn) or ""
    doc = doc.strip().split("\n\n", 1)[0].replace("\n", " ").strip()
    return {"signature": signature, "doc": doc[:240]}
