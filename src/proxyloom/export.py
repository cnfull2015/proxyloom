"""Serialization of Flow objects to JSON, NDJSON, and HAR 1.2."""

from __future__ import annotations

import base64
import json
import urllib.parse
from typing import Any
from urllib.parse import urlsplit

from ._version import __version__
from .models import Flow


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
            "creator": {"name": "ProxyLoom", "version": __version__},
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
