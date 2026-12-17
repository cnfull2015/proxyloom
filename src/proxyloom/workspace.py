"""Python SDK: a thin local-service client over the shared ProxyLoom tool layer.

Every method performs one authenticated HTTP request to ``proxyloom serve``.
For custom flows or future tools use :meth:`Workspace.call_tool` directly.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from .models import Flow
from .service_client import ServiceClient

PathLike = Union[str, Path]


def _abs_path(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    return str(Path(value).expanduser().resolve())


def _compact(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if value is not None}


def _sunny_encode_args(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return {"$bytes_base64": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, (list, tuple)):
        return [_sunny_encode_args(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): _sunny_encode_args(item) for key, item in value.items()}
    return value


class Workspace:
    """Thin Python client for a local ``proxyloom serve`` instance.

    Example::

        from proxyloom import Workspace

        ws = Workspace(home=".proxyloom")       # service already running
        session = ws.start_proxy(port=0)
        try:
            # route your HTTP client through session["proxy_url"]
            flow = ws.wait_for_flow(after_id="f_000000", path="/api/", timeout=10)
            print(flow.status, flow.response_json)
            replayed = ws.replay_flow(flow.id, headers={"X-Debug": "1"})
        finally:
            ws.stop_proxy(session["session_id"])
    """

    def __init__(
        self,
        *,
        home: Optional[PathLike] = None,
        api_url: Optional[str] = None,
        token: Optional[str] = None,
        env_file: Optional[PathLike] = None,
        timeout: float = 30.0,
    ) -> None:
        self.service = ServiceClient(
            home=home, api_url=api_url, token=token, env_file=env_file, timeout=timeout
        )

    @property
    def api_url(self) -> str:
        return self.service.api_url

    @property
    def home(self) -> Path:
        return self.service.config.home

    # ------------------------------------------------------------------
    # Generic layer
    # ------------------------------------------------------------------
    def call_tool(self, name: str, arguments: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        """Invoke any tool exposed by ``proxyloom tools list``."""
        return self.service.call_tool(name, arguments)

    def list_tools(self) -> list[dict[str, Any]]:
        return self.service.list_tools()

    def status(self) -> dict[str, Any]:
        return self.service.status()

    # ------------------------------------------------------------------
    # Proxy sessions
    # ------------------------------------------------------------------
    def start_proxy(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        https: bool = False,
        upstream_ca_file: Optional[PathLike] = None,
        insecure_upstream: bool = False,
        max_body_bytes: Optional[int] = None,
        max_message_bytes: Optional[int] = None,
        max_flows: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Start a session and return its info dict (session_id, proxy_url, ...)."""
        args = _compact(
            {
                "host": host,
                "port": port,
                "https": https,
                "upstream_ca_file": _abs_path(str(upstream_ca_file)) if upstream_ca_file else None,
                "insecure_upstream": insecure_upstream if insecure_upstream else None,
                "max_body_bytes": max_body_bytes,
                "max_message_bytes": max_message_bytes,
                "max_flows": max_flows,
                "timeout": timeout,
            }
        )
        return self.call_tool("proxy_start", args)["session"]

    def list_proxies(self, session_id: Optional[str] = None) -> dict[str, Any]:
        """Return ``{"sessions": [...], "active_session_id": ...}``."""
        return self.call_tool("proxy_list", _compact({"session_id": session_id}))

    def stop_proxy(self, session_id: Optional[str] = None) -> dict[str, Any]:
        """Stop a session and return its final info dict."""
        return self.call_tool("proxy_stop", _compact({"session_id": session_id}))["session"]

    # ------------------------------------------------------------------
    # Flows
    # ------------------------------------------------------------------
    def list_flows(
        self,
        *,
        session_id: Optional[str] = None,
        file: Optional[PathLike] = None,
        limit: int = 1000,
        kind: Optional[str] = None,
        method: Optional[str] = None,
        host: Optional[str] = None,
        status: Optional[int] = None,
        path: Optional[str] = None,
        search: Optional[str] = None,
        replay_of: Optional[str] = None,
    ) -> list[Flow]:
        """Return complete typed Flow objects (newest first)."""
        args = _compact(
            {
                "session_id": session_id,
                "file": _abs_path(str(file)) if file is not None else None,
                "limit": limit,
                "full": True,
                "kind": kind,
                "method": method,
                "host": host,
                "status": status,
                "path": path,
                "search": search,
                "replay_of": replay_of,
            }
        )
        result = self.call_tool("flows_list", args)
        return [Flow.from_dict(item) for item in result["flows"]]

    def flows_page(
        self,
        *,
        session_id: Optional[str] = None,
        file: Optional[PathLike] = None,
        limit: int = 20,
        full: bool = False,
        **filters: Any,
    ) -> dict[str, Any]:
        """Return the raw tool payload with summaries/full items, total, and source."""
        args = _compact(
            {
                "session_id": session_id,
                "file": _abs_path(str(file)) if file is not None else None,
                "limit": limit,
                "full": full,
                **filters,
            }
        )
        return self.call_tool("flows_list", args)

    def get_flow(
        self,
        flow_id: str,
        *,
        session_id: Optional[str] = None,
        file: Optional[PathLike] = None,
    ) -> Flow:
        args = _compact(
            {
                "flow_id": flow_id,
                "session_id": session_id,
                "file": _abs_path(str(file)) if file is not None else None,
            }
        )
        return Flow.from_dict(self.call_tool("flows_get", args)["flow"])

    def wait_for_flow(
        self,
        *,
        session_id: Optional[str] = None,
        after_id: Optional[str] = None,
        timeout: float = 10.0,
        kind: Optional[str] = None,
        method: Optional[str] = None,
        host: Optional[str] = None,
        status: Optional[int] = None,
        path: Optional[str] = None,
        search: Optional[str] = None,
        replay_of: Optional[str] = None,
    ) -> Flow:
        """Wait for a matching live flow; raises ``ToolError(code='timeout')`` on deadline."""
        args = _compact(
            {
                "session_id": session_id,
                "after_id": after_id,
                "timeout": timeout,
                "kind": kind,
                "method": method,
                "host": host,
                "status": status,
                "path": path,
                "search": search,
                "replay_of": replay_of,
            }
        )
        return Flow.from_dict(self.call_tool("flows_wait", args)["flow"])

    def clear_flows(self, session_id: Optional[str] = None) -> dict[str, Any]:
        return self.call_tool("flows_clear", _compact({"session_id": session_id}))

    def replay_flow(
        self,
        flow_id: str,
        *,
        session_id: Optional[str] = None,
        file: Optional[PathLike] = None,
        headers: Optional[Mapping[str, Optional[str]]] = None,
        body: Optional[Union[str, bytes, bytearray]] = None,
        timeout: Optional[float] = None,
    ) -> Flow:
        args: dict[str, Any] = {"flow_id": flow_id}
        if session_id:
            args["session_id"] = session_id
        if file is not None:
            args["file"] = _abs_path(str(file))
        if headers is not None:
            args["headers"] = dict(headers)
        if body is not None:
            if isinstance(body, str):
                args["body_text"] = body
            elif isinstance(body, (bytes, bytearray)):
                args["body_base64"] = base64.b64encode(bytes(body)).decode("ascii")
            else:
                raise TypeError("body must be str, bytes, bytearray, or None")
        if timeout is not None:
            args["timeout"] = timeout
        return Flow.from_dict(self.call_tool("flows_replay", args)["flow"])

    def export_flows(
        self,
        *,
        format: str = "json",
        output_path: Optional[PathLike] = None,
        session_id: Optional[str] = None,
        file: Optional[PathLike] = None,
        limit: int = 5000,
        kind: Optional[str] = None,
        method: Optional[str] = None,
        host: Optional[str] = None,
        status: Optional[int] = None,
        path: Optional[str] = None,
        search: Optional[str] = None,
        replay_of: Optional[str] = None,
    ) -> dict[str, Any]:
        """Return the raw export payload: ``content`` or ``path`` plus count/format/source."""
        args = _compact(
            {
                "session_id": session_id,
                "file": _abs_path(str(file)) if file is not None else None,
                "format": format,
                "output_path": _abs_path(str(output_path)) if output_path is not None else None,
                "limit": limit,
                "kind": kind,
                "method": method,
                "host": host,
                "status": status,
                "path": path,
                "search": search,
                "replay_of": replay_of,
            }
        )
        return self.call_tool("flows_export", args)

    # ------------------------------------------------------------------
    # CA helpers
    # ------------------------------------------------------------------
    def ca_show(self) -> dict[str, Any]:
        return self.call_tool("ca_show", {})

    def ca_init(self) -> dict[str, Any]:
        return self.call_tool("ca_init", {})

    # ------------------------------------------------------------------
    # SunnyNet Full backend
    # ------------------------------------------------------------------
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
        max_body_bytes: Optional[int] = None,
    ) -> dict[str, Any]:
        """Start an embedded official SunnyNet Full session; returns its info dict."""
        args = _compact(
            {
                "port": port,
                "install_cert": install_cert,
                "set_ie_proxy": set_ie_proxy,
                "random_ja3": random_ja3,
                "process_names": process_names,
                "process_pids": process_pids,
                "process_all": process_all,
                "driver_mode": driver_mode,
                "script_code": script_code,
                "proxy_url": proxy_url,
                "proxy_timeout": proxy_timeout,
                "dns_server": dns_server,
                "out_router_ip": out_router_ip,
                "must_tcp": must_tcp,
                "disable_tcp": disable_tcp,
                "disable_udp": disable_udp,
                "hold_protocols": hold_protocols,
                "hold_timeout_ms": hold_timeout_ms,
                "max_events": max_events,
                "max_body_bytes": max_body_bytes,
            }
        )
        return self.call_tool("sunny_start", args)["session"]

    def list_sunny(self, session_id: Optional[str] = None) -> dict[str, Any]:
        return self.call_tool("sunny_list", _compact({"session_id": session_id}))

    def stop_sunny(self, session_id: Optional[str] = None) -> dict[str, Any]:
        return self.call_tool("sunny_stop", _compact({"session_id": session_id}))["session"]

    def sunny_catalog(self, session_id: Optional[str] = None) -> dict[str, Any]:
        return self.call_tool("sunny_catalog", _compact({"session_id": session_id}))

    def sunny_events_page(
        self,
        *,
        session_id: Optional[str] = None,
        limit: int = 50,
        full: bool = False,
        **filters: Any,
    ) -> dict[str, Any]:
        """Return the raw Sunny event list payload (summaries or complete events)."""
        args = _compact({"session_id": session_id, "limit": limit, "full": full, **filters})
        return self.call_tool("sunny_events_list", args)

    def list_sunny_events(
        self, *, session_id: Optional[str] = None, limit: int = 1000, **filters: Any
    ) -> list[dict[str, Any]]:
        """Return complete Sunny events, newest first, across all protocols."""
        return self.sunny_events_page(session_id=session_id, limit=limit, full=True, **filters)["events"]

    def get_sunny_event(self, event_id: str, *, session_id: Optional[str] = None) -> dict[str, Any]:
        return self.call_tool("sunny_event_get", _compact({"session_id": session_id, "event_id": event_id}))["event"]

    def wait_for_sunny_event(
        self,
        *,
        session_id: Optional[str] = None,
        after_id: Optional[str] = None,
        timeout: float = 10.0,
        **filters: Any,
    ) -> dict[str, Any]:
        """Wait for a matching event; held events are returned before release."""
        args = _compact(
            {"session_id": session_id, "after_id": after_id, "timeout": timeout, **filters}
        )
        return self.call_tool("sunny_events_wait", args)["event"]

    def clear_sunny_events(self, session_id: Optional[str] = None) -> dict[str, Any]:
        return self.call_tool("sunny_events_clear", _compact({"session_id": session_id}))

    def export_sunny_events(
        self,
        *,
        session_id: Optional[str] = None,
        format: str = "json",
        output_path: Optional[PathLike] = None,
        limit: int = 5000,
        **filters: Any,
    ) -> dict[str, Any]:
        args = _compact(
            {
                "session_id": session_id,
                "format": format,
                "output_path": _abs_path(str(output_path)) if output_path is not None else None,
                "limit": limit,
                **filters,
            }
        )
        return self.call_tool("sunny_events_export", args)

    def set_sunny_script(
        self, code: str, *, session_id: Optional[str] = None, page: Optional[str] = None
    ) -> dict[str, Any]:
        return self.call_tool(
            "sunny_script_set", _compact({"session_id": session_id, "code": code, "page": page})
        )

    def release_sunny_event(self, event_id: str, *, session_id: Optional[str] = None) -> dict[str, Any]:
        return self.call_tool(
            "sunny_event_release", _compact({"session_id": session_id, "event_id": event_id})
        )

    def create_sunny_object(
        self, kind: str, *, session_id: Optional[str] = None, identifier: Optional[str] = None
    ) -> dict[str, Any]:
        return self.call_tool(
            "sunny_object_create",
            _compact({"session_id": session_id, "kind": kind, "identifier": identifier}),
        )

    def release_sunny_object(self, object_id: str, *, session_id: Optional[str] = None) -> dict[str, Any]:
        return self.call_tool(
            "sunny_object_release", _compact({"session_id": session_id, "object_id": object_id})
        )

    def call_sunny(
        self,
        target: str,
        method: str,
        *arguments: Any,
        session_id: Optional[str] = None,
        event_id: Optional[str] = None,
        object_name: str = "event",
        object_id: Optional[str] = None,
    ) -> Any:
        """Call any public SunnyNet SDK method/function; bytes args are base64-tagged."""
        args = _compact(
            {
                "session_id": session_id,
                "target": target,
                "method": method,
                "args": _sunny_encode_args(list(arguments)),
                "event_id": event_id,
                "object": object_name,
                "object_id": object_id,
            }
        )
        return self.call_tool("sunny_call", args)["result"]
