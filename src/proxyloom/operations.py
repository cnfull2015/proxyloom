"""Common tool/service layer shared by MCP, the one-shot CLI, and the SDK.

Nothing in this module imports an MCP/CLI/SDK transport. Methods return plain
JSON-ready payloads matching the schemas in :mod:`proxyloom.tool_specs`.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import secrets
import shutil
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

from .ca import CertificateAuthority, MitmUnavailableError
from .config import resolve_home
from .export import serialize_flows
from .models import Flow
from .proxy import ReplayError
from .session import ProxySession
from .store import filter_flows
from .sunny_backend import (
    OFFICIAL_VERSION,
    SunnySession,
    static_catalog as sunny_static_catalog,
    sunny_sdk_status,
)
from .sunny_store import summarize_event
from .tool_specs import (
    DEFAULT_LIST_LIMIT,
    ToolError,
    validate_tool_arguments,
)

_QUERY_FILTERS = ("kind", "method", "host", "status", "path", "search", "replay_of")


class OperationService:
    """Thread-safe session manager implementing the shared ProxyLoom tools."""

    def __init__(self, home: Optional[os.PathLike[str] | str] = None) -> None:
        self.home = resolve_home(home)
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._sessions: "OrderedDict[str, ProxySession]" = OrderedDict()
        self._active_id: Optional[str] = None
        self._sunny_lock = threading.RLock()
        self._sunny_lifecycle_lock = threading.RLock()
        self._sunny_sessions: "OrderedDict[str, SunnySession]" = OrderedDict()
        self._sunny_active_id: Optional[str] = None
        self._shutting_down = threading.Event()

    # ------------------------------------------------------------------
    # Discovery / control
    # ------------------------------------------------------------------
    def list_tools(self) -> list[dict[str, Any]]:
        from .tool_specs import list_tool_specs

        return [spec.to_mcp_tool() for spec in list_tool_specs()]

    def call_tool(self, name: str, arguments: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Validate and execute one tool, returning its JSON-ready payload."""
        args = validate_tool_arguments(name, arguments or {})
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:  # pragma: no cover - all specs have handlers
            raise ToolError("unknown_tool", f"unknown tool: {name}")
        try:
            return handler(args)
        except ToolError:
            raise
        except ReplayError as exc:
            raise ToolError("replay_failed", exc.message, details={"status": exc.status}) from exc
        except MitmUnavailableError as exc:
            raise ToolError("unavailable", str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise ToolError("operation_failed", str(exc)) from exc

    # ------------------------------------------------------------------
    # Session helpers
    # ------------------------------------------------------------------
    def _new_session(
        self,
        session_id: str,
        *,
        proxy_host: str = "127.0.0.1",
        proxy_port: int = 0,
        https: bool = False,
        upstream_ca_file: Optional[str] = None,
        upstream_verify: bool = True,
        max_body_bytes: int = 1024 * 1024,
        max_message_bytes: int = 16 * 1024 * 1024,
        max_flows: int = 1000,
        timeout: float = 30.0,
        log_level: str = "INFO",
        journal_path: Optional[Path] = None,
    ) -> ProxySession:
        session_dir = self.home / "sessions" / session_id
        session = ProxySession(
            session_id,
            self.home,
            session_dir,
            proxy_host=proxy_host,
            proxy_port=proxy_port,
            https=https,
            upstream_ca_file=Path(upstream_ca_file) if upstream_ca_file else None,
            upstream_verify=upstream_verify,
            max_body_bytes=max_body_bytes,
            max_message_bytes=max_message_bytes,
            max_flows=max_flows,
            timeout=timeout,
            log_level=log_level,
            journal_path=journal_path,
        )
        return session

    def _require_running(self) -> None:
        if self._shutting_down.is_set():
            raise ToolError("shutting_down", "ProxyLoom service is shutting down")

    def _resolve_session(self, session_id: Optional[str]) -> ProxySession:
        with self._lock:
            chosen = session_id or self._active_id
            if not chosen:
                raise ToolError(
                    "no_active_session",
                    "no active proxy session; call proxy_start first",
                )
            session = self._sessions.get(chosen)
        if session is None:
            raise ToolError("session_not_found", f"proxy session not found: {chosen}")
        return session

    def _list_session_info(self) -> tuple[list[dict[str, Any]], Optional[str]]:
        with self._lock:
            active = self._active_id
            sessions = list(self._sessions.items())
        infos = [session.to_info(active=(sid == active)) for sid, session in sessions]
        return infos, active

    # ------------------------------------------------------------------
    # Proxy session tools
    # ------------------------------------------------------------------
    def start_proxy(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        https: bool = False,
        upstream_ca_file: Optional[str] = None,
        insecure_upstream: bool = False,
        max_body_bytes: int = 1024 * 1024,
        max_message_bytes: int = 16 * 1024 * 1024,
        max_flows: int = 1000,
        timeout: float = 30.0,
        log_level: str = "INFO",
        journal_path: Optional[Path] = None,
    ) -> dict[str, Any]:
        """Start and register a new embedded session; returns ``{"session": info}``."""
        self._require_running()
        with self._lifecycle_lock:
            session_id = "ps_" + secrets.token_hex(4)
            session = self._new_session(
                session_id,
                proxy_host=host,
                proxy_port=port,
                https=https,
                upstream_ca_file=upstream_ca_file,
                upstream_verify=not insecure_upstream,
                max_body_bytes=max_body_bytes,
                max_message_bytes=max_message_bytes,
                max_flows=max_flows,
                timeout=timeout,
                log_level=log_level,
                journal_path=journal_path,
            )
            try:
                session.start(wait=10.0)
            except BaseException:
                # start() already stops/closes on failure; make sure nothing lingers.
                try:
                    session.stop(timeout=1.0)
                except Exception:  # noqa: BLE001
                    pass
                raise
            with self._lock:
                self._sessions[session_id] = session
                self._active_id = session_id
                info = session.to_info(active=True)
            return {"session": info}

    def list_proxies(self, *, session_id: Optional[str] = None) -> dict[str, Any]:
        if session_id:
            session = self._resolve_session(session_id)
            with self._lock:
                active = self._active_id == session.session_id
            return {
                "sessions": [session.to_info(active=active)],
                "active_session_id": self._active_id,
            }
        infos, active = self._list_session_info()
        return {"sessions": infos, "active_session_id": active}

    def stop_proxy(self, *, session_id: Optional[str] = None) -> dict[str, Any]:
        with self._lifecycle_lock:
            session = self._resolve_session(session_id)
            sid = session.session_id
            with self._lock:
                removed = self._sessions.pop(sid, None)
                if self._active_id == sid:
                    self._active_id = next(reversed(self._sessions), None) if self._sessions else None
            if removed is None:
                raise ToolError("session_not_found", f"proxy session not found: {sid}")
            try:
                removed.stop(timeout=5.0)
            except BaseException:
                # If stopping failed, put the session back so the caller can retry.
                with self._lock:
                    self._sessions[sid] = removed
                    if self._active_id is None:
                        self._active_id = sid
                raise
            return {"session": removed.to_info(active=False)}

    # ------------------------------------------------------------------
    # Source helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _load_flows_file(file: str) -> tuple[list[Flow], dict[str, Any]]:
        path = Path(file).expanduser().resolve()
        if not path.is_file():
            raise ToolError("file_not_found", f"capture file not found: {path}")
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise ToolError("invalid_capture_file", f"could not read capture file {path}: {exc}") from exc
        stripped = text.strip()
        if not stripped:
            return [], {"type": "file", "path": str(path)}
        items: list[Any]
        try:
            document = json.loads(stripped)
        except ValueError:
            items = []
            for line_number, line in enumerate(text.splitlines(), 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    items.append(json.loads(line))
                except ValueError as exc:
                    raise ToolError(
                        "invalid_capture_file",
                        f"invalid JSON on line {line_number} of {path}: {exc}",
                    ) from exc
        else:
            if isinstance(document, dict) and isinstance(document.get("flows"), list):
                items = document["flows"]
            elif isinstance(document, list):
                items = document
            elif isinstance(document, dict):
                items = [document]
            else:
                raise ToolError("invalid_capture_file", "capture file must contain Flow objects")
        flows: list[Flow] = []
        for index, item in enumerate(items, 1):
            if not isinstance(item, dict) or "id" not in item or "kind" not in item:
                raise ToolError(
                    "invalid_capture_file",
                    f"capture item {index} in {path} is not a ProxyLoom Flow object "
                    "(HAR is export-only; use a JSON export or NDJSON capture)",
                )
            try:
                flows.append(Flow.from_dict(item))
            except (TypeError, ValueError, KeyError) as exc:
                raise ToolError(
                    "invalid_capture_file",
                    f"capture item {index} in {path} is not a valid ProxyLoom Flow: {exc}",
                ) from exc
        return flows, {"type": "file", "path": str(path)}

    def _flows_from_source(
        self, session_id: Optional[str], file: Optional[str]
    ) -> tuple[list[Flow], dict[str, Any]]:
        if file and session_id:
            raise ToolError("source_conflict", "provide either session_id or file, not both")
        if file:
            return self._load_flows_file(file)
        session = self._resolve_session(session_id)
        return (
            session.store.query(newest_first=False),
            {"type": "session", "session_id": session.session_id},
        )

    @staticmethod
    def _filters(args: dict[str, Any]) -> dict[str, Any]:
        return {name: args.get(name) for name in _QUERY_FILTERS if args.get(name) is not None}

    # ------------------------------------------------------------------
    # Flow tools
    # ------------------------------------------------------------------
    def list_flows(
        self,
        *,
        session_id: Optional[str] = None,
        file: Optional[str] = None,
        limit: int = DEFAULT_LIST_LIMIT,
        full: bool = False,
        **filters: Any,
    ) -> dict[str, Any]:
        flows, source = self._flows_from_source(session_id, file)
        matched = filter_flows(flows, limit=None, newest_first=True, **filters)
        total = len(matched)
        selected = matched[:limit]
        return {
            "flows": [flow.to_dict() if full else flow.summary() for flow in selected],
            "total": total,
            "returned": len(selected),
            "source": source,
        }

    def get_flow(
        self, flow_id: str, *, session_id: Optional[str] = None, file: Optional[str] = None
    ) -> dict[str, Any]:
        if file and session_id:
            raise ToolError("source_conflict", "provide either session_id or file, not both")
        if file:
            flows, _ = self._load_flows_file(file)
            flow = next((item for item in reversed(flows) if item.id == flow_id), None)
        else:
            flow = self._resolve_session(session_id).store.get(flow_id)
        if flow is None:
            raise ToolError("flow_not_found", f"flow not found: {flow_id}")
        return {"flow": flow.to_dict()}

    def wait_flow(
        self,
        *,
        session_id: Optional[str] = None,
        after_id: Optional[str] = None,
        timeout: float = 10.0,
        **filters: Any,
    ) -> dict[str, Any]:
        session = self._resolve_session(session_id)
        after_number: Optional[int] = None
        if after_id:
            if not after_id.startswith("f_") or not after_id[2:].isdigit():
                raise ToolError("invalid_arguments", "after_id must look like f_000001")
            after_number = int(after_id[2:])
        deadline = time.monotonic() + timeout
        while True:
            self._require_running()
            with self._lock:
                if self._sessions.get(session.session_id) is not session:
                    raise ToolError("session_not_found", f"proxy session stopped: {session.session_id}")
            candidates = session.store.query(limit=5000, newest_first=True, **filters)
            for flow in candidates:
                if after_number is not None:
                    if not flow.id.startswith("f_") or not flow.id[2:].isdigit():
                        continue
                    if int(flow.id[2:]) <= after_number:
                        continue
                return {"flow": flow.to_dict()}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ToolError("timeout", f"no matching flow within {timeout:g}s")
            time.sleep(min(0.05, remaining))

    def clear_flows(self, *, session_id: Optional[str] = None) -> dict[str, Any]:
        session = self._resolve_session(session_id)
        return {"cleared": session.store.clear(), "session_id": session.session_id}

    def export_flows(
        self,
        *,
        session_id: Optional[str] = None,
        file: Optional[str] = None,
        format: str = "json",
        output_path: Optional[str] = None,
        limit: int = 5000,
        **filters: Any,
    ) -> dict[str, Any]:
        flows, source = self._flows_from_source(session_id, file)
        matched = filter_flows(flows, limit=None, newest_first=True, **filters)
        selected = matched[:limit]
        try:
            text = serialize_flows(selected, format)
        except ValueError as exc:
            raise ToolError("invalid_arguments", str(exc)) from exc
        if format == "har":
            count = sum(1 for flow in selected if flow.kind == "http")
        else:
            count = len(selected)
        payload: dict[str, Any] = {"format": format, "count": count, "source": source}
        if output_path:
            target = Path(output_path).expanduser().resolve()
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="\n")
            except OSError as exc:
                raise ToolError("export_failed", f"could not write export file {target}: {exc}") from exc
            payload["path"] = str(target)
        else:
            payload["content"] = text
        return payload

    def replay_flow(
        self,
        flow_id: str,
        *,
        session_id: Optional[str] = None,
        file: Optional[str] = None,
        headers: Optional[dict[str, Optional[str]]] = None,
        body: Optional[bytes] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        self._require_running()
        ephemeral: Optional[ProxySession] = None
        try:
            if file:
                offline_flows, _ = self._load_flows_file(file)
                original = next((item for item in reversed(offline_flows) if item.id == flow_id), None)
                if original is None:
                    raise ToolError("flow_not_found", f"flow not found: {flow_id}")
                if session_id:
                    target: Optional[ProxySession] = self._resolve_session(session_id)
                else:
                    # Offline replay does not pollute a live active session
                    # unless the caller explicitly names one.
                    target = None
                if target is None:
                    with self._lifecycle_lock:
                        ephemeral = self._new_session(
                            "replay_" + secrets.token_hex(4),
                            proxy_host="127.0.0.1",
                            proxy_port=0,
                            timeout=30.0,
                        )
                        ephemeral.start(wait=10.0)
                    target = ephemeral
                    new_flow = target.replay(
                        original=original, headers=headers, body=body, timeout=timeout
                    )
                    return {"flow": new_flow.to_dict()}
                new_flow = target.replay(
                    original=original, headers=headers, body=body, timeout=timeout
                )
                return {"flow": new_flow.to_dict()}
            target = self._resolve_session(session_id)
            new_flow = target.replay(
                flow_id=flow_id, headers=headers, body=body, timeout=timeout
            )
            return {"flow": new_flow.to_dict()}
        finally:
            if ephemeral is not None:
                try:
                    ephemeral.stop(timeout=5.0)
                finally:
                    shutil.rmtree(ephemeral.session_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # SunnyNet Full backend
    # ------------------------------------------------------------------
    def _resolve_sunny_session(self, session_id: Optional[str]) -> SunnySession:
        with self._sunny_lock:
            chosen = session_id or self._sunny_active_id
            if not chosen:
                raise ToolError(
                    "no_active_sunny_session",
                    "no active SunnyNet session; call sunny_start first",
                )
            session = self._sunny_sessions.get(chosen)
        if session is None:
            raise ToolError("sunny_session_not_found", f"SunnyNet session not found: {chosen}")
        return session

    def _sunny_sessions_info(self) -> tuple[list[dict[str, Any]], Optional[str]]:
        with self._sunny_lock:
            active = self._sunny_active_id
            sessions = list(self._sunny_sessions.items())
        return [session.to_info(active=(sid == active)) for sid, session in sessions], active

    def sunny_overview(self) -> dict[str, Any]:
        infos, active = self._sunny_sessions_info()
        return {"sessions": infos, "active_sunny_session_id": active}

    def start_sunny(
        self,
        *,
        port: int = 0,
        install_cert: bool = False,
        set_ie_proxy: bool = False,
        random_ja3: bool = False,
        process_names: Optional[list[str]] = None,
        process_pids: Optional[list[int]] = None,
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
        hold_protocols: Optional[list[str]] = None,
        hold_timeout_ms: int = 5000,
        max_events: int = 5000,
        max_body_bytes: int = 1024 * 1024,
    ) -> dict[str, Any]:
        self._require_running()
        with self._sunny_lifecycle_lock:
            session_id = "ss_" + secrets.token_hex(4)
            session_dir = self.home / "sessions" / session_id
            session: Optional[SunnySession] = None
            try:
                session = SunnySession(
                    session_id,
                    self.home,
                    session_dir,
                    port=port,
                    install_cert=install_cert,
                    set_ie_proxy=set_ie_proxy,
                    random_ja3=random_ja3,
                    process_names=tuple(process_names or ()),
                    process_pids=tuple(process_pids or ()),
                    process_all=process_all,
                    driver_mode=driver_mode,
                    script_code=script_code,
                    proxy_url=proxy_url,
                    proxy_timeout=proxy_timeout,
                    dns_server=dns_server,
                    out_router_ip=out_router_ip,
                    must_tcp=must_tcp,
                    disable_tcp=disable_tcp,
                    disable_udp=disable_udp,
                    hold_protocols=tuple(hold_protocols or ()),
                    hold_timeout_ms=hold_timeout_ms,
                    max_events=max_events,
                    max_body_bytes=max_body_bytes,
                )
                session.start()
            except ToolError:
                if session is not None:
                    try:
                        session.stop()
                    except Exception:  # noqa: BLE001
                        pass
                raise
            except Exception as exc:  # noqa: BLE001
                if session is not None:
                    try:
                        session.stop()
                    except Exception:  # noqa: BLE001
                        pass
                raise ToolError("sunny_start_failed", f"{type(exc).__name__}: {exc}") from exc
            with self._sunny_lock:
                self._sunny_sessions[session_id] = session
                self._sunny_active_id = session_id
                info = session.to_info(active=True)
            return {"session": info}

    def list_sunny(self, *, session_id: Optional[str] = None) -> dict[str, Any]:
        if session_id:
            session = self._resolve_sunny_session(session_id)
            _infos, active = self._sunny_sessions_info()
            return {"sessions": [session.to_info(active=(active == session_id))], "active_sunny_session_id": active}
        infos, active = self._sunny_sessions_info()
        return {"sessions": infos, "active_sunny_session_id": active}

    def stop_sunny(self, *, session_id: Optional[str] = None) -> dict[str, Any]:
        with self._sunny_lifecycle_lock:
            session = self._resolve_sunny_session(session_id)
            sid = session.session_id
            with self._sunny_lock:
                removed = self._sunny_sessions.pop(sid, None)
                if self._sunny_active_id == sid:
                    self._sunny_active_id = next(reversed(self._sunny_sessions), None) if self._sunny_sessions else None
            if removed is None:
                raise ToolError("sunny_session_not_found", f"SunnyNet session not found: {sid}")
            try:
                removed.stop()
            except BaseException:
                with self._sunny_lock:
                    self._sunny_sessions[sid] = removed
                    if self._sunny_active_id is None:
                        self._sunny_active_id = sid
                raise
            return {"session": removed.to_info(active=False)}

    def list_sunny_events(
        self,
        *,
        session_id: Optional[str] = None,
        full: bool = False,
        limit: int = 50,
        protocol: Optional[str] = None,
        event_type: Optional[str] = None,
        url: Optional[str] = None,
        method: Optional[str] = None,
        pid: Optional[int] = None,
        message_type: Optional[str] = None,
        search: Optional[str] = None,
        after_id: Optional[str] = None,
    ) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        self._validate_sunny_after_id(after_id)
        events, total = session.event_store.query(
            protocol=protocol,
            event_type=event_type,
            url=url,
            method=method,
            pid=pid,
            message_type=message_type,
            search=search,
            after_id=after_id,
            limit=limit,
            newest_first=True,
        )
        return {
            "events": [dict(event) if full else summarize_event(event) for event in events],
            "total": total,
            "returned": len(events),
            "session_id": session.session_id,
        }

    def get_sunny_event(self, event_id: str, *, session_id: Optional[str] = None) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        event = session.event_store.get(event_id)
        if event is None:
            raise ToolError("event_not_found", f"Sunny event not found: {event_id}")
        return {"event": dict(event)}

    @staticmethod
    def _validate_sunny_after_id(after_id: Optional[str]) -> None:
        if after_id is None:
            return
        if not after_id.startswith("se_") or not after_id[3:].isdigit():
            raise ToolError("invalid_arguments", "after_id must look like se_000001")

    def wait_sunny_event(
        self,
        *,
        session_id: Optional[str] = None,
        after_id: Optional[str] = None,
        timeout: float = 10.0,
        protocol: Optional[str] = None,
        event_type: Optional[str] = None,
        url: Optional[str] = None,
        method: Optional[str] = None,
        pid: Optional[int] = None,
        message_type: Optional[str] = None,
        search: Optional[str] = None,
    ) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        self._validate_sunny_after_id(after_id)
        deadline = time.monotonic() + timeout
        while True:
            self._require_running()
            with self._sunny_lock:
                if self._sunny_sessions.get(session.session_id) is not session:
                    raise ToolError("sunny_session_not_found", f"Sunny session stopped: {session.session_id}")
            if not session.running:
                raise ToolError("sunny_not_running", f"Sunny session {session.session_id} is not running")
            events, _total = session.event_store.query(
                protocol=protocol,
                event_type=event_type,
                url=url,
                method=method,
                pid=pid,
                message_type=message_type,
                search=search,
                after_id=after_id,
                limit=5000,
                newest_first=True,
            )
            if events:
                return {"event": dict(events[0])}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ToolError("timeout", f"no matching Sunny event within {timeout:g}s")
            time.sleep(min(0.05, remaining))

    def clear_sunny_events(self, *, session_id: Optional[str] = None) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        return {"cleared": session.event_store.clear(), "session_id": session.session_id}

    def export_sunny_events(
        self,
        *,
        session_id: Optional[str] = None,
        format: str = "json",
        output_path: Optional[str] = None,
        limit: int = 5000,
        protocol: Optional[str] = None,
        event_type: Optional[str] = None,
        url: Optional[str] = None,
        method: Optional[str] = None,
        pid: Optional[int] = None,
        message_type: Optional[str] = None,
        search: Optional[str] = None,
        after_id: Optional[str] = None,
    ) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        self._validate_sunny_after_id(after_id)
        events, _total = session.event_store.query(
            protocol=protocol,
            event_type=event_type,
            url=url,
            method=method,
            pid=pid,
            message_type=message_type,
            search=search,
            after_id=after_id,
            limit=limit,
            newest_first=True,
        )
        copies = [dict(event) for event in events]
        if format == "ndjson":
            text = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in copies)
        elif format == "json":
            text = json.dumps(
                {
                    "service": "proxyloom",
                    "protocol": "sunny",
                    "sdk_version": OFFICIAL_VERSION,
                    "session_id": session.session_id,
                    "events": copies,
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n"
        else:
            raise ToolError("invalid_arguments", "format must be json or ndjson")
        payload: dict[str, Any] = {
            "format": format,
            "count": len(copies),
            "session_id": session.session_id,
            "source": {"type": "sunny_session", "session_id": session.session_id},
        }
        if output_path:
            target = Path(output_path).expanduser().resolve()
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="\n")
            except OSError as exc:
                raise ToolError("export_failed", f"could not write export file {target}: {exc}") from exc
            payload["path"] = str(target)
        else:
            payload["content"] = text
        return payload

    def set_sunny_script(
        self, code: str, *, session_id: Optional[str] = None, page: Optional[str] = None
    ) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        return session.set_script(code, page=page)

    def release_sunny_event(self, event_id: str, *, session_id: Optional[str] = None) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        return session.release_event(event_id)

    def create_sunny_object(
        self, kind: str, *, session_id: Optional[str] = None, identifier: Optional[str] = None
    ) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        return session.create_object(kind, identifier=identifier)

    def release_sunny_object(self, object_id: str, *, session_id: Optional[str] = None) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        return session.release_object(object_id)

    def call_sunny(
        self,
        target: str,
        method: str,
        args: Optional[list[Any]] = None,
        *,
        session_id: Optional[str] = None,
        event_id: Optional[str] = None,
        object_name: str = "event",
        object_id: Optional[str] = None,
    ) -> dict[str, Any]:
        session = self._resolve_sunny_session(session_id)
        call_args = list(args or [])
        if target == "session":
            result = session.call_session(method, call_args)
        elif target == "event":
            if not event_id:
                raise ToolError("invalid_arguments", "event_id is required when target=event")
            result = session.call_event(event_id, object_name, method, call_args)
        elif target == "object":
            if not object_id:
                raise ToolError("invalid_arguments", "object_id is required when target=object")
            result = session.call_object(object_id, method, call_args)
        elif target in ("tcp_tools", "udp_tools", "websocket_tools", "tools"):
            result = session.call_module(target, method, call_args)
        else:
            raise ToolError("invalid_arguments", f"unsupported sunny_call target: {target}")
        return {"result": result}

    def sunny_catalog(self, *, session_id: Optional[str] = None) -> dict[str, Any]:
        with self._sunny_lock:
            has_session = bool(session_id or self._sunny_active_id)
        if has_session:
            try:
                session = self._resolve_sunny_session(session_id)
                catalog = session.catalog()
                catalog["available"] = True
                catalog["sdk_status"] = sunny_sdk_status()
                return catalog
            except ToolError:
                if session_id:
                    raise
        return sunny_static_catalog()

    # ------------------------------------------------------------------
    # CA tools
    # ------------------------------------------------------------------
    def ca_show(self) -> dict[str, Any]:
        return CertificateAuthority(self.home).info()

    def ca_init(self) -> dict[str, Any]:
        ca = CertificateAuthority(self.home)
        try:
            ca.ensure()
        except MitmUnavailableError as exc:
            raise ToolError("unavailable", str(exc)) from exc
        except (RuntimeError, ValueError, OSError) as exc:
            raise ToolError("ca_init_failed", str(exc)) from exc
        return ca.info()

    # ------------------------------------------------------------------
    # Tool dispatch
    # ------------------------------------------------------------------
    def _tool_proxy_start(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.start_proxy(**{key: value for key, value in args.items() if value is not None})

    def _tool_proxy_list(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.list_proxies(session_id=args.get("session_id"))

    def _tool_proxy_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.stop_proxy(session_id=args.get("session_id"))

    def _tool_flows_list(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = args.get("limit")
        return self.list_flows(
            session_id=args.get("session_id"),
            file=args.get("file"),
            limit=limit if limit is not None else DEFAULT_LIST_LIMIT,
            full=bool(args.get("full", False)),
            **self._filters(args),
        )

    def _tool_flows_get(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.get_flow(
            args["flow_id"], session_id=args.get("session_id"), file=args.get("file")
        )

    def _tool_flows_wait(self, args: dict[str, Any]) -> dict[str, Any]:
        timeout = args.get("timeout")
        return self.wait_flow(
            session_id=args.get("session_id"),
            after_id=args.get("after_id") or None,
            timeout=float(timeout) if timeout is not None else 10.0,
            **self._filters(args),
        )

    def _tool_flows_clear(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.clear_flows(session_id=args.get("session_id"))

    def _tool_flows_export(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = args.get("limit")
        return self.export_flows(
            session_id=args.get("session_id"),
            file=args.get("file"),
            format=args.get("format", "json"),
            output_path=args.get("output_path") or None,
            limit=int(limit) if limit is not None else 5000,
            **self._filters(args),
        )

    def _tool_flows_replay(self, args: dict[str, Any]) -> dict[str, Any]:
        has_text = args.get("body_text") is not None
        has_base64 = args.get("body_base64") is not None
        if has_text and has_base64:
            raise ToolError("invalid_arguments", "body_text and body_base64 are mutually exclusive")
        body: Optional[bytes] = None
        if has_text:
            body = str(args["body_text"]).encode("utf-8")
        elif has_base64:
            try:
                body = base64.b64decode(str(args["body_base64"]).encode("ascii"), validate=True)
            except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
                raise ToolError("invalid_arguments", "body_base64 is not valid base64") from exc
        headers = args.get("headers")
        if headers is not None and not isinstance(headers, dict):
            raise ToolError("invalid_arguments", "headers must be an object")
        return self.replay_flow(
            args["flow_id"],
            session_id=args.get("session_id"),
            file=args.get("file"),
            headers=headers,
            body=body,
            timeout=args.get("timeout"),
        )

    def _tool_ca_show(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.ca_show()

    def _tool_ca_init(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.ca_init()

    # ------------------------------------------------------------------
    # SunnyNet Full tool dispatch
    # ------------------------------------------------------------------
    @staticmethod
    def _sunny_filter_args(args: dict[str, Any]) -> dict[str, Any]:
        names = ("protocol", "event_type", "url", "method", "pid", "message_type", "search", "after_id")
        return {name: args.get(name) for name in names if args.get(name) is not None}

    def _tool_sunny_start(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.start_sunny(**{key: value for key, value in args.items() if value is not None})

    def _tool_sunny_list(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.list_sunny(session_id=args.get("session_id") or None)

    def _tool_sunny_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.stop_sunny(session_id=args.get("session_id") or None)

    def _tool_sunny_events_list(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.list_sunny_events(
            session_id=args.get("session_id") or None,
            full=bool(args.get("full", False)),
            limit=int(args.get("limit", 50) or 50),
            **self._sunny_filter_args(args),
        )

    def _tool_sunny_event_get(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.get_sunny_event(args["event_id"], session_id=args.get("session_id") or None)

    def _tool_sunny_events_wait(self, args: dict[str, Any]) -> dict[str, Any]:
        timeout = args.get("timeout")
        return self.wait_sunny_event(
            session_id=args.get("session_id") or None,
            timeout=float(timeout) if timeout is not None else 10.0,
            **self._sunny_filter_args(args),
        )

    def _tool_sunny_events_clear(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.clear_sunny_events(session_id=args.get("session_id") or None)

    def _tool_sunny_events_export(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = args.get("limit")
        return self.export_sunny_events(
            session_id=args.get("session_id") or None,
            format=args.get("format", "json"),
            output_path=args.get("output_path") or None,
            limit=int(limit) if limit is not None else 5000,
            **self._sunny_filter_args(args),
        )

    def _tool_sunny_script_set(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.set_sunny_script(
            args["code"], session_id=args.get("session_id") or None, page=args.get("page")
        )

    def _tool_sunny_event_release(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.release_sunny_event(args["event_id"], session_id=args.get("session_id") or None)

    def _tool_sunny_object_create(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.create_sunny_object(
            args["kind"], session_id=args.get("session_id") or None, identifier=args.get("identifier")
        )

    def _tool_sunny_object_release(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.release_sunny_object(args["object_id"], session_id=args.get("session_id") or None)

    def _tool_sunny_call(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.call_sunny(
            args["target"],
            args["method"],
            args.get("args") or [],
            session_id=args.get("session_id") or None,
            event_id=args.get("event_id") or None,
            object_name=args.get("object") or "event",
            object_id=args.get("object_id") or None,
        )

    def _tool_sunny_catalog(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.sunny_catalog(session_id=args.get("session_id") or None)

    # ------------------------------------------------------------------
    # Direct helpers for embeddings/tests
    # ------------------------------------------------------------------
    def next_flow(self, session_id: Optional[str] = None, timeout: float = 0.05) -> Optional[Flow]:
        """Return the next newly captured flow from a session's live queue."""
        return self._resolve_session(session_id).next_flow(timeout=timeout)

    def list_sessions_unlocked(self) -> list[dict[str, Any]]:
        return self._list_session_info()[0]

    def shutdown(self) -> None:
        """Stop all sessions and reject further work (idempotent)."""
        self._shutting_down.set()
        with self._lifecycle_lock:
            with self._lock:
                sessions = list(self._sessions.values())
                self._sessions.clear()
                self._active_id = None
            for session in sessions:
                try:
                    session.stop(timeout=5.0)
                except Exception:  # noqa: BLE001
                    pass
        with self._sunny_lifecycle_lock:
            with self._sunny_lock:
                sunny_sessions = list(self._sunny_sessions.values())
                self._sunny_sessions.clear()
                self._sunny_active_id = None
            for sunny in sunny_sessions:
                try:
                    sunny.stop()
                except Exception:  # noqa: BLE001
                    pass
