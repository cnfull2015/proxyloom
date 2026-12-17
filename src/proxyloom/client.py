"""Python SDK: ``ProxyClient`` for a running daemon and ``Proxy`` for managed lifecycles."""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Union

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
from .errors import FlowWaitTimeout, ProxyAPIError, ProxyLoomError, ProxyNotRunningError
from .models import Flow
from .util import read_json_file


class ProxyClient:
    """Synchronous client for the authenticated loopback control API."""

    def __init__(self, home: Optional[Union[str, os.PathLike[str]]] = None, timeout: float = 10.0) -> None:
        self.home = resolve_home(home)
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _state(self) -> dict[str, Any]:
        state = read_json_file(self.home / "server.json")
        if not isinstance(state, dict) or not state.get("control_url") or not state.get("control_token"):
            raise ProxyNotRunningError(
                f"no running ProxyLoom instance found for state directory {self.home}; "
                "start one with 'proxyloom start' or use Proxy(...).start()"
            )
        return state

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        body: Optional[Mapping[str, Any]] = None,
        auth: bool = True,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        state = self._state()
        url = str(state["control_url"]).rstrip("/") + path
        if params:
            filtered = {key: value for key, value in params.items() if value is not None}
            if filtered:
                url += "?" + urllib.parse.urlencode(filtered)
        data: Optional[bytes] = None
        headers = {"Accept": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {state['control_token']}"
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=timeout or self.timeout) as response:
                raw = response.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            message = f"HTTP {exc.code}"
            code = "api_error"
            try:
                payload = json.loads(exc.read().decode("utf-8"))
                error = payload.get("error", {})
                message = str(error.get("message", message))
                code = str(error.get("code", code))
            except (ValueError, OSError, AttributeError):
                pass
            raise ProxyAPIError(exc.code, message, code) from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise ProxyNotRunningError(
                f"cannot reach ProxyLoom control API for {self.home}: {exc}"
            ) from exc

    # ------------------------------------------------------------------
    # Basic operations
    # ------------------------------------------------------------------
    def health(self, timeout: float = 1.0) -> dict[str, Any]:
        return self._request("GET", "/health", auth=False, timeout=timeout)

    def is_running(self) -> bool:
        try:
            payload = self.health(timeout=0.5)
            return bool(payload.get("ok"))
        except (ProxyLoomError, ProxyAPIError):
            return False

    def status(self) -> dict[str, Any]:
        return self._request("GET", "/status")

    def stop(self) -> dict[str, Any]:
        return self._request("POST", "/shutdown", body={})

    def flows(
        self,
        *,
        kind: Optional[str] = None,
        method: Optional[str] = None,
        host: Optional[str] = None,
        status: Optional[int] = None,
        path: Optional[str] = None,
        search: Optional[str] = None,
        replay_of: Optional[str] = None,
        limit: int = 1000,
    ) -> list[Flow]:
        params: dict[str, Any] = {
            "kind": kind,
            "method": method,
            "host": host,
            "status": status,
            "path": path,
            "search": search,
            "replay_of": replay_of,
            "limit": limit,
            "full": "1",
        }
        payload = self._request("GET", "/flows", params=params)
        return [Flow.from_dict(item) for item in payload.get("flows", [])]

    def summaries(self, **filters: Any) -> list[dict[str, Any]]:
        filters["full"] = False
        filters.setdefault("limit", 50)
        payload = self._request("GET", "/flows", params=filters)
        return list(payload.get("flows", []))

    def get(self, flow_id: str) -> Flow:
        payload = self._request("GET", f"/flows/{urllib.parse.quote(flow_id, safe='')}")
        return Flow.from_dict(payload["flow"])

    def clear(self) -> int:
        return int(self._request("DELETE", "/flows").get("cleared", 0))

    def replay(
        self,
        flow_id: str,
        *,
        headers: Optional[Mapping[str, Optional[str]]] = None,
        body: Optional[Union[bytes, bytearray, str]] = None,
        timeout: Optional[float] = None,
    ) -> Flow:
        request_body: dict[str, Any] = {"id": flow_id}
        if headers is not None:
            request_body["headers"] = dict(headers)
        if body is not None:
            if isinstance(body, str):
                raw_body = body.encode("utf-8")
            elif isinstance(body, (bytes, bytearray)):
                raw_body = bytes(body)
            else:
                raise TypeError("body must be bytes, bytearray, str, or None")
            request_body["body_base64"] = base64.b64encode(raw_body).decode("ascii")
        if timeout is not None:
            request_body["timeout"] = timeout
        # The daemon may wait for the upstream; allow more than the default local timeout.
        control_timeout = max(self.timeout, (timeout or DEFAULT_TIMEOUT) + 5.0)
        payload = self._request("POST", "/replay", body=request_body, timeout=control_timeout)
        return Flow.from_dict(payload["flow"])

    def wait_for(
        self,
        predicate: Optional[Callable[[Flow], bool]] = None,
        *,
        timeout: float = 10.0,
        poll: float = 0.05,
        after_id: Optional[str] = None,
        **filters: Any,
    ) -> Flow:
        """Poll until the newest matching flow arrives, or raise ``FlowWaitTimeout``."""
        deadline = time.monotonic() + timeout
        after_number = _flow_number(after_id) if after_id else None
        limit = filters.pop("limit", 1000)
        while True:
            flows = self.flows(limit=limit, **filters)
            for flow in flows:  # newest first
                if after_number is not None and (_flow_number(flow.id) or 0) <= after_number:
                    continue
                if predicate is None or predicate(flow):
                    return flow
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FlowWaitTimeout(timeout)
            time.sleep(min(poll, remaining))

    def export(
        self,
        path: Union[str, os.PathLike[str]],
        *,
        format: str = "json",
        limit: int = 5000,
        **filters: Any,
    ) -> int:
        """Export captured flows as JSON, NDJSON, or HAR 1.2. Returns the flow count."""
        if format not in ("json", "ndjson", "har"):
            raise ValueError("format must be json, ndjson, or har")
        flows = self.flows(limit=limit, **filters)
        text = serialize_flows(flows, format)
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        return len(flows)


def _flow_number(flow_id: Optional[str]) -> Optional[int]:
    if not flow_id or not flow_id.startswith("f_"):
        return None
    try:
        return int(flow_id[2:])
    except ValueError:
        return None


def serialize_flows(flows: list[Flow], format: str = "json") -> str:
    """Serialize full flows as JSON, NDJSON, or HAR 1.2 text."""
    if format == "json":
        payload = {"service": "proxyloom", "flows": [flow.to_dict() for flow in flows]}
        return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if format == "ndjson":
        return "".join(json.dumps(flow.to_dict(), ensure_ascii=False) + "\n" for flow in flows)
    if format == "har":
        return json.dumps(flows_to_har(flows), ensure_ascii=False, indent=2) + "\n"
    raise ValueError("format must be json, ndjson, or har")


def flows_to_har(flows: list[Flow]) -> dict[str, Any]:
    """Convert HTTP flows into a minimal HAR 1.2 archive."""
    from urllib.parse import urlsplit

    entries: list[dict[str, Any]] = []
    for flow in flows:
        if flow.kind != "http":
            continue
        parsed = urlsplit(flow.url)
        query: list[dict[str, str]] = []
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
            query.append({"name": key, "value": value})
        request_headers = [
            {"name": name, "value": value} for name, value in flow.request_headers.items()
        ]
        response_headers = [
            {"name": name, "value": value} for name, value in flow.response_headers.items()
        ]
        posted = flow.request_text
        entries.append(
            {
                "startedDateTime": flow.started_at,
                "time": flow.duration_ms,
                "request": {
                    "method": flow.method,
                    "url": flow.url,
                    "httpVersion": "HTTP/1.1",
                    "cookies": [],
                    "headers": request_headers,
                    "queryString": query,
                    "headersSize": -1,
                    "bodySize": flow.request_body_size,
                },
                "response": {
                    "status": flow.status or 0,
                    "statusText": "",
                    "httpVersion": "HTTP/1.1",
                    "cookies": [],
                    "headers": response_headers,
                    "content": _har_content(flow),
                    "redirectURL": flow.response_headers.get("location", ""),
                    "headersSize": -1,
                    "bodySize": flow.response_body_size,
                },
                "cache": {},
                "timings": {"send": 0, "wait": flow.duration_ms, "receive": 0},
                "_proxyloom": {"id": flow.id, "error": flow.error, "replayOf": flow.replay_of},
            }
        )
        if posted:
            entries[-1]["request"]["postData"] = {
                "mimeType": flow.request_headers.get("content-type", ""),
                "text": posted,
            }
    return {
        "log": {
            "version": "1.2",
            "creator": {"name": "ProxyLoom", "version": "1.0.0"},
            "pages": [
                {
                    "startedDateTime": entries[0]["startedDateTime"] if entries else "",
                    "id": "page_1",
                    "title": "ProxyLoom capture",
                    "pageTimings": {},
                }
            ],
            "entries": entries,
        }
    }


def _har_content(flow: Flow) -> dict[str, Any]:
    text = flow.response_text
    content: dict[str, Any] = {
        "size": flow.response_body_size,
        "mimeType": flow.response_headers.get("content-type", ""),
        "text": text,
    }
    if not text and flow.response_body:
        # HAR 1.2 supports base64 content for binary payloads.
        content["text"] = base64.b64encode(flow.response_body).decode("ascii")
        content["encoding"] = "base64"
    return content


class Proxy:
    """Managed ProxyLoom daemon for Python applications.

    Example::

        from proxyloom import Proxy

        with Proxy(port=0, https=True) as proxy:
            # configure your HTTP client to use proxy.url
            flow = proxy.wait_for(lambda f: f.path.startswith("/api/"))
            print(flow.status, flow.response_json)
    """

    def __init__(
        self,
        *,
        home: Optional[Union[str, os.PathLike[str]]] = None,
        port: int = DEFAULT_PROXY_PORT,
        control_port: Optional[int] = None,
        host: str = DEFAULT_PROXY_HOST,
        https: bool = False,
        upstream_ca_file: Optional[Union[str, os.PathLike[str]]] = None,
        upstream_verify: bool = True,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
        max_flows: int = DEFAULT_MAX_FLOWS,
        timeout: float = DEFAULT_TIMEOUT,
        log_level: str = "INFO",
    ) -> None:
        if control_port is None:
            control_port = port + 1 if port > 0 else 0
        self.settings = Settings(
            home=resolve_home(home),
            proxy_host=host,
            proxy_port=port,
            control_port=control_port,
            https=https,
            upstream_ca_file=Path(upstream_ca_file) if upstream_ca_file is not None else None,
            upstream_verify=upstream_verify,
            max_body_bytes=max_body_bytes,
            max_message_bytes=max_message_bytes,
            max_flows=max_flows,
            timeout=timeout,
            log_level=log_level,
        )
        self.settings.validate()
        self._state: Optional[dict[str, Any]] = None
        self._client: Optional[ProxyClient] = None

    @property
    def url(self) -> str:
        if self._state is None:
            raise ProxyNotRunningError("proxy has not been started")
        return str(self._state["proxy_url"])

    @property
    def proxy_url(self) -> str:
        return self.url

    @property
    def client(self) -> ProxyClient:
        if self._client is None:
            raise ProxyNotRunningError("proxy has not been started")
        return self._client

    def start(self, wait: float = 10.0) -> "Proxy":
        state = start_daemon(self.settings, wait=wait)
        self._state = state
        self._client = ProxyClient(self.settings.home)
        return self

    def stop(self) -> dict[str, Any]:
        if self._client is None:
            return {"stopped": False, "reason": "not_started"}
        result = stop_daemon(self.settings)
        self._state = None
        self._client = None
        return result

    def env(self) -> dict[str, str]:
        """Environment variables that route common HTTP clients through this proxy."""
        url = self.url
        return {
            "HTTP_PROXY": url,
            "HTTPS_PROXY": url,
            "http_proxy": url,
            "https_proxy": url,
        }

    def flows(self, **kwargs: Any) -> list[Flow]:
        return self.client.flows(**kwargs)

    def get(self, flow_id: str) -> Flow:
        return self.client.get(flow_id)

    def clear(self) -> int:
        return self.client.clear()

    def replay(self, flow_id: str, **kwargs: Any) -> Flow:
        return self.client.replay(flow_id, **kwargs)

    def wait_for(self, predicate: Optional[Callable[[Flow], bool]] = None, **kwargs: Any) -> Flow:
        return self.client.wait_for(predicate, **kwargs)

    def export(self, path: Union[str, os.PathLike[str]], **kwargs: Any) -> int:
        return self.client.export(path, **kwargs)

    def __enter__(self) -> "Proxy":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()
