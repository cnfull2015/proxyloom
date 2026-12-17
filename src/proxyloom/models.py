"""Public flow model used by the proxy engine and the Python SDK."""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from .util import body_to_wire, decode_wire_body, iso_time, try_json


@dataclass
class Flow:
    """One HTTP exchange or CONNECT tunnel handled by ProxyLoom.

    For HTTP flows the request and response bodies are held as raw wire bytes.
    Use :meth:`to_dict` for the canonical JSON representation consumed by other
    applications. ``kind == "tunnel"`` flows describe opaque CONNECT relays.
    """

    id: str = ""
    kind: str = "http"
    method: str = "GET"
    url: str = ""
    scheme: str = "http"
    host: str = ""
    port: int = 80
    path: str = "/"
    status: Optional[int] = None
    started_at: str = field(default_factory=iso_time)
    duration_ms: float = 0.0
    request_headers: dict[str, str] = field(default_factory=dict)
    request_body: bytes = b""
    request_body_size: int = 0
    request_body_truncated: bool = False
    response_headers: dict[str, str] = field(default_factory=dict)
    response_body: bytes = b""
    response_body_size: int = 0
    response_body_truncated: bool = False
    error: Optional[str] = None
    rule: str = "capture-all"
    mitm: bool = False
    replay_of: Optional[str] = None
    source: str = "proxy"
    bytes_client_to_server: int = 0
    bytes_server_to_client: int = 0

    @property
    def request_text(self) -> str:
        return decode_wire_body(
            self.request_body, self.request_headers, truncated=self.request_body_truncated
        )

    @property
    def response_text(self) -> str:
        return decode_wire_body(
            self.response_body, self.response_headers, truncated=self.response_body_truncated
        )

    @property
    def request_json(self) -> Any:
        return try_json(self.request_text) if not self.request_body_truncated else None

    @property
    def response_json(self) -> Any:
        return try_json(self.response_text) if not self.response_body_truncated else None

    @property
    def ok(self) -> bool:
        return self.error is None and self.status is not None and self.status < 400

    def to_dict(self) -> dict[str, Any]:
        """Return the canonical, JSON-serializable wire representation."""
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "started_at": self.started_at,
            "duration_ms": round(self.duration_ms, 3),
            "method": self.method,
            "url": self.url,
            "scheme": self.scheme,
            "host": self.host,
            "port": self.port,
            "path": self.path,
            "status": self.status,
            "error": self.error,
            "rule": self.rule,
            "mitm": self.mitm,
            "replay_of": self.replay_of,
            "source": self.source,
        }
        if self.kind == "http":
            data["request"] = body_to_wire(
                self.request_body,
                self.request_headers,
                self.request_body_size,
                self.request_body_truncated,
            )
            data["response"] = (
                body_to_wire(
                    self.response_body,
                    self.response_headers,
                    self.response_body_size,
                    self.response_body_truncated,
                )
                if self.status is not None
                else None
            )
        else:
            data["bytes_client_to_server"] = self.bytes_client_to_server
            data["bytes_server_to_client"] = self.bytes_server_to_client
        return data

    def summary(self) -> dict[str, Any]:
        """Return the compact representation used in flow lists."""
        return {
            "id": self.id,
            "kind": self.kind,
            "started_at": self.started_at,
            "duration_ms": round(self.duration_ms, 3),
            "method": self.method,
            "url": self.url,
            "path": self.path,
            "status": self.status,
            "error": self.error,
            "mitm": self.mitm,
            "replay_of": self.replay_of,
            "source": self.source,
            "request_body_size": self.request_body_size,
            "response_body_size": self.response_body_size,
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Flow":
        """Rebuild a Flow from its wire dictionary."""
        kind = str(data.get("kind", "http"))
        flow = cls(
            id=str(data.get("id", "")),
            kind=kind,
            method=str(data.get("method", "GET")),
            url=str(data.get("url", "")),
            scheme=str(data.get("scheme", "http")),
            host=str(data.get("host", "")),
            port=int(data.get("port", 80)),
            path=str(data.get("path", "/")),
            status=data.get("status"),
            started_at=str(data.get("started_at", "")) or iso_time(),
            duration_ms=float(data.get("duration_ms", 0.0)),
            error=data.get("error"),
            rule=str(data.get("rule", "capture-all")),
            mitm=bool(data.get("mitm", False)),
            replay_of=data.get("replay_of"),
            source=str(data.get("source", "proxy")),
            bytes_client_to_server=int(data.get("bytes_client_to_server", 0)),
            bytes_server_to_client=int(data.get("bytes_server_to_client", 0)),
        )
        request = data.get("request")
        if isinstance(request, Mapping) and kind == "http":
            flow.request_headers = {
                str(k).lower(): str(v) for k, v in (request.get("headers") or {}).items()
            }
            flow.request_body, flow.request_body_size, flow.request_body_truncated = _decode_body(request)
        response = data.get("response")
        if isinstance(response, Mapping) and kind == "http":
            flow.response_headers = {
                str(k).lower(): str(v) for k, v in (response.get("headers") or {}).items()
            }
            flow.response_body, flow.response_body_size, flow.response_body_truncated = _decode_body(response)
        return flow

    @classmethod
    def from_json(cls, text: str) -> "Flow":
        return cls.from_dict(json.loads(text))


def _decode_body(view: Mapping[str, Any]) -> tuple[bytes, int, bool]:
    raw_b64 = str(view.get("body_base64", "") or "")
    try:
        raw = base64.b64decode(raw_b64.encode("ascii"), validate=True) if raw_b64 else b""
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid body_base64 in flow") from exc
    size = int(view.get("body_size", len(raw)))
    return raw, size, bool(view.get("body_truncated", False))


def flow_summary_from_dict(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a compact summary from a full wire flow."""
    request = data.get("request") if isinstance(data.get("request"), Mapping) else {}
    response = data.get("response") if isinstance(data.get("response"), Mapping) else {}
    return {
        "id": data.get("id", ""),
        "kind": data.get("kind", "http"),
        "started_at": data.get("started_at", ""),
        "duration_ms": data.get("duration_ms", 0.0),
        "method": data.get("method", ""),
        "url": data.get("url", ""),
        "status": data.get("status"),
        "error": data.get("error"),
        "mitm": data.get("mitm", False),
        "replay_of": data.get("replay_of"),
        "source": data.get("source", "proxy"),
        "request_body_size": int(request.get("body_size", 0) or 0) if request else 0,
        "response_body_size": int(response.get("body_size", 0) or 0) if response else 0,
    }
