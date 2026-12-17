"""Tool contract shared by MCP, CLI, and the Python SDK.

The definitions are plain JSON Schema objects so they can be advertised
directly by the MCP ``tools/list`` method and validated without any third-party
dependency. The operation layer implements exactly these tools.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

DEFAULT_TOOL_PORT = 0
DEFAULT_LIST_LIMIT = 20
DEFAULT_EXPORT_LIMIT = 5000


class ToolError(Exception):
    """A domain or validation error that can be shown to an Agent or user."""

    def __init__(self, code: str, message: str, *, details: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            error["details"] = self.details
        return {"error": error}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, bool]

    def to_mcp_tool(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {"title": self.title, **self.annotations},
        }


SESSION_PROP = {
    "type": "string",
    "description": "Session id returned by proxy_start. Omit to use the active (most recently started) session.",
}
FILE_PROP = {
    "type": "string",
    "description": "Offline capture file: a ProxyLoom JSON export or NDJSON with one full Flow per line.",
}
FILTER_PROPERTIES: dict[str, Any] = {
    "kind": {"type": "string", "enum": ["http", "tunnel"], "description": "Flow kind."},
    "method": {"type": "string", "description": "HTTP method, case-insensitive."},
    "host": {
        "type": "string",
        "description": "Hostname filter, case-insensitive; shell wildcards like *.example.test are accepted.",
    },
    "status": {"type": "integer", "minimum": 100, "maximum": 999, "description": "Exact HTTP status code."},
    "path": {"type": "string", "description": "Case-insensitive substring of path and query."},
    "search": {
        "type": "string",
        "description": "Case-insensitive substring search across URL, headers, decoded bodies, and error text.",
    },
    "replay_of": {"type": "string", "description": "Only flows replayed from this original flow id."},
}


def _object(
    properties: Optional[dict[str, Any]] = None,
    required: Optional[list[str]] = None,
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties or {},
        "required": required or [],
        "additionalProperties": False,
    }


def _with_session_file(extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    props: dict[str, Any] = {"session_id": SESSION_PROP, "file": FILE_PROP}
    props.update(extra or {})
    return props


def _filtered_properties(extra_before: Optional[dict[str, Any]] = None, **extra_after: Any) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if extra_before:
        props.update(extra_before)
    props.update(FILTER_PROPERTIES)
    props.update(extra_after)
    return props


_READ_ONLY = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="proxy_start",
        title="Start local proxy session",
        description=(
            "Start an embedded ProxyLoom forward proxy and return its session_id and proxy_url. "
            "The default port 0 picks a free loopback port. HTTP bodies are captured; HTTPS is an opaque "
            "CONNECT tunnel unless https=true is explicitly enabled (then clients must trust the returned "
            "ca_cert). Stop the session with proxy_stop when finished."
        ),
        input_schema=_object(
            {
                "host": {"type": "string", "default": "127.0.0.1", "description": "Bind host (default loopback)."},
                "port": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 65535,
                    "default": DEFAULT_TOOL_PORT,
                    "description": "Proxy listen port; 0 (default) picks a free port.",
                },
                "https": {
                    "type": "boolean",
                    "default": False,
                    "description": "Enable opt-in HTTPS body interception with a local CA.",
                },
                "upstream_ca_file": {
                    "type": "string",
                    "description": "Extra PEM CA bundle used to verify upstream HTTPS servers.",
                },
                "insecure_upstream": {
                    "type": "boolean",
                    "default": False,
                    "description": "Disable upstream TLS verification (controlled local testing only).",
                },
                "max_body_bytes": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1048576,
                    "description": "Maximum stored body bytes per direction.",
                },
                "max_message_bytes": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 16777216,
                    "description": "Maximum buffered request/response body size.",
                },
                "max_flows": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1000,
                    "description": "Maximum flows retained in memory.",
                },
                "timeout": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 300,
                    "default": 30.0,
                    "description": "Upstream and client socket timeout in seconds.",
                },
            }
        ),
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    ),
    ToolSpec(
        name="proxy_list",
        title="List or inspect proxy sessions",
        description=(
            "List active proxy sessions with their URLs, HTTPS setting, journal paths, and capture stats. "
            "Pass session_id to inspect only that session. The active session is the most recently started one."
        ),
        input_schema=_object({"session_id": SESSION_PROP}),
        annotations=_READ_ONLY,
    ),
    ToolSpec(
        name="proxy_stop",
        title="Stop proxy session",
        description=(
            "Stop a proxy session and return its final info and stats. The NDJSON journal remains on disk "
            "at journal_path. If session_id is omitted, the active session is stopped."
        ),
        input_schema=_object({"session_id": SESSION_PROP}),
        annotations={
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    ),
    ToolSpec(
        name="flows_list",
        title="List captured flows",
        description=(
            "List recent flows (newest first) from a live proxy session or an offline capture file. "
            "Provide file for offline use or session_id for a live session; if neither is given the active "
            "session is used. Results are compact summaries unless full=true. Common filters: kind, method, "
            "host, status, path, search, replay_of."
        ),
        input_schema=_object(
            _filtered_properties(
                _with_session_file(),
                limit={
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5000,
                    "default": DEFAULT_LIST_LIMIT,
                    "description": "Maximum flows to return.",
                },
                full={
                    "type": "boolean",
                    "default": False,
                    "description": "Return complete Flow objects (including bodies) instead of summaries.",
                },
            )
        ),
        annotations=_READ_ONLY,
    ),
    ToolSpec(
        name="flows_get",
        title="Get one captured flow",
        description=(
            "Return one complete Flow (headers, original body bytes as base64, decoded text/JSON views, "
            "status, timing, error) by id from a live session or an offline capture file. Check "
            "request/response.body_truncated; never treat a truncated body as complete."
        ),
        input_schema=_object(
            _with_session_file(
                {"flow_id": {"type": "string", "description": "Flow id such as f_000001."}}
            ),
            required=["flow_id"],
        ),
        annotations=_READ_ONLY,
    ),
    ToolSpec(
        name="flows_wait",
        title="Wait for a matching flow",
        description=(
            "Block until a matching flow appears in a live session, then return it complete. Use after_id "
            "with the last known flow id to ignore old flows. Returns an error with code 'timeout' on "
            "deadline. Not available for offline files."
        ),
        input_schema=_object(
            _filtered_properties(
                {
                    "session_id": SESSION_PROP,
                    "after_id": {
                        "type": "string",
                        "description": "Ignore flows whose numeric id is at or before this id, e.g. f_000001.",
                    },
                },
                timeout={
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 300,
                    "default": 10.0,
                    "description": "Maximum seconds to wait.",
                },
            )
        ),
        annotations=_READ_ONLY,
    ),
    ToolSpec(
        name="flows_replay",
        title="Replay an HTTP flow upstream",
        description=(
            "Send a fresh upstream request using the stored method, URL, headers, and body, optionally "
            "overriding headers and body. Returns a new Flow whose replay_of points at the original. "
            "Without file the original is loaded from the active/target session. With file the original "
            "comes from the offline capture; if session_id is also given the new flow is recorded in that "
            "session, otherwise an ephemeral engine performs the replay. Truncated request bodies require "
            "an explicit body override. Tunnels cannot be replayed."
        ),
        input_schema=_object(
            _with_session_file(
                {
                    "flow_id": {"type": "string", "description": "Original HTTP flow id to replay."},
                    "headers": {
                        "type": "object",
                        "additionalProperties": {"type": ["string", "null"]},
                        "description": "Header overrides; null removes a header. Names are case-insensitive.",
                    },
                    "body_text": {
                        "type": "string",
                        "description": "Replacement body encoded as UTF-8. Mutually exclusive with body_base64.",
                    },
                    "body_base64": {
                        "type": "string",
                        "description": "Replacement raw body as base64. Mutually exclusive with body_text.",
                    },
                    "timeout": {
                        "type": "number",
                        "minimum": 0.05,
                        "maximum": 300,
                        "description": "Upstream timeout for this replay in seconds.",
                    },
                }
            ),
            required=["flow_id"],
        ),
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    ),
    ToolSpec(
        name="flows_clear",
        title="Clear captured flows",
        description=(
            "Clear flows from a live session's memory and truncate that session's journal. "
            "Flow ids keep increasing. Offline files cannot be cleared through this tool."
        ),
        input_schema=_object({"session_id": SESSION_PROP}),
        annotations={
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    ToolSpec(
        name="flows_export",
        title="Export captured flows",
        description=(
            "Export full flows from a live session or offline capture file as JSON, NDJSON, or HAR 1.2. "
            "If output_path is omitted the serialized text is returned in content; otherwise it is written "
            "to that path and path is returned. FILTERS apply before limit; HAR includes HTTP flows only."
        ),
        input_schema=_object(
            _filtered_properties(
                _with_session_file(),
                format={
                    "type": "string",
                    "enum": ["json", "ndjson", "har"],
                    "default": "json",
                    "description": "Serialization format.",
                },
                output_path={
                    "type": "string",
                    "description": "Optional destination file. Parent directories are created.",
                },
                limit={
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5000,
                    "default": DEFAULT_EXPORT_LIMIT,
                    "description": "Maximum flows to export.",
                },
            )
        ),
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    ToolSpec(
        name="ca_show",
        title="Show local HTTPS CA",
        description="Show whether the local HTTPS interception CA exists, its paths, and its SHA-256 fingerprint.",
        input_schema=_object(),
        annotations=_READ_ONLY,
    ),
    ToolSpec(
        name="ca_init",
        title="Initialize local HTTPS CA",
        description=(
            "Create the local CA certificate/key used by https=true sessions if missing. Requires the "
            "optional cryptography dependency. ProxyLoom never installs the CA into a system trust store."
        ),
        input_schema=_object(),
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    ),
    ToolSpec(
        name="sunny_start",
        title="Start SunnyNet Full session",
        description=(
            "Start an embedded official SunnyNet Full SDK v1.5.2 engine and capture all public event "
            "categories: HTTP (request/response/error), WebSocket and WSS (connection_success/send/receive/close), "
            "TCP (about/ok/send/receive/close), UDP (send/receive/closed), and script log/code events. "
            "Default port 0 picks a free loopback port. Options can enable system certificate install, IE proxy, "
            "process/driver/TUN capture, upstream proxy, DNS/outbound IP, TCP modes and Full script code. "
            "Use hold_protocols with sunny_event_release (plus sunny_call event actions) for live mutation; "
            "use sunny_call / sunny_object_create for every other official SDK method. Stop with sunny_stop."
        ),
        input_schema=_object(
            {
                "port": {"type": "integer", "minimum": 0, "maximum": 65535, "default": 0, "description": "SunnyNet listen port; 0 picks a free loopback port."},
                "install_cert": {"type": "boolean", "default": False, "description": "Install SunnyNet's certificate into the system trust store (may require administrator)."},
                "set_ie_proxy": {"type": "boolean", "default": False, "description": "Set the Windows/IE system proxy to this session after start."},
                "random_ja3": {"type": "boolean", "default": False, "description": "Enable SunnyNet random JA3."},
                "process_names": {"type": "array", "items": {"type": "string", "minLength": 1}, "description": "Process names to capture (opens a driver; requires privileges)."},
                "process_pids": {"type": "array", "items": {"type": "integer", "minimum": 1}, "description": "Process PIDs to capture (opens a driver; requires privileges)."},
                "process_all": {"type": "boolean", "default": False, "description": "Capture all processes through the SunnyNet driver."},
                "driver_mode": {"type": "integer", "enum": [0, 1, 2], "description": "Driver mode: 0=Proxifier, 1=NFAPI, 2=TUN. Defaults to 0 when process capture is requested."},
                "script_code": {"type": "string", "description": "Full SDK script code to load after start (script editing requires Full)."},
                "proxy_url": {"type": "string", "description": "Optional upstream HTTP/SOCKS5 proxy URL (http:// or socket5://)."},
                "proxy_timeout": {"type": "integer", "minimum": 1, "maximum": 3600, "default": 30, "description": "Upstream proxy timeout in seconds."},
                "dns_server": {"type": "string", "description": "Custom DNS server."},
                "out_router_ip": {"type": "string", "description": "Outbound IP for upstream connections."},
                "must_tcp": {"type": "boolean", "description": "Enable/disable SunnyNet must-TCP behavior."},
                "disable_tcp": {"type": "boolean", "default": False, "description": "Disable non-HTTP TCP handling."},
                "disable_udp": {"type": "boolean", "default": False, "description": "Disable UDP handling."},
                "hold_protocols": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["http", "websocket", "wss", "tcp", "udp"]},
                    "description": "Protocols whose callbacks pause up to hold_timeout_ms until sunny_event_release. 'websocket' covers both WS and WSS.",
                },
                "hold_timeout_ms": {"type": "integer", "minimum": 100, "maximum": 120000, "default": 5000, "description": "Maximum time a held callback waits for release."},
                "max_events": {"type": "integer", "minimum": 1, "maximum": 100000, "default": 5000, "description": "Maximum Sunny events kept in memory."},
                "max_body_bytes": {"type": "integer", "minimum": 1, "maximum": 16777216, "default": 1048576, "description": "Maximum stored bytes per event/body/frame."},
            }
        ),
        annotations={
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    ),
    ToolSpec(
        name="sunny_list",
        title="List or inspect SunnyNet Full sessions",
        description="List active SunnyNet Full sessions with engine version, port, script support, options, holds, and event stats. Pass session_id to inspect one session.",
        input_schema=_object({"session_id": {"type": "string", "description": "Sunny session id returned by sunny_start; omit to use the active session."}}),
        annotations=_READ_ONLY,
    ),
    ToolSpec(
        name="sunny_stop",
        title="Stop SunnyNet Full session",
        description="Stop a SunnyNet Full session, release its held callbacks, unload drivers/system proxy it set, and return final info. The sunny_events.ndjson journal remains on disk.",
        input_schema=_object({"session_id": {"type": "string", "description": "Sunny session id; omit to stop the active Sunny session."}}),
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    ),
    ToolSpec(
        name="sunny_events_list",
        title="List SunnyNet Full events",
        description=(
            "List SunnyNet Full events (newest first) from HTTP, WebSocket/WSS, TCP, UDP, and script callbacks. "
            "Returns compact summaries unless full=true. Filters: protocol, event_type, url (substring), method, "
            "pid, message_type, search, after_id. Use full event get for bodies/frames."
        ),
        input_schema=_object(
            {
                "session_id": {"type": "string", "description": "Sunny session id; omit to use the active Sunny session."},
                "protocol": {"type": "string", "enum": list(("http", "websocket", "wss", "tcp", "udp", "script")), "description": "Protocol filter. websocket includes WS and WSS; wss selects secure WebSocket only."},
                "event_type": {"type": "string", "description": "Event type such as request, response, error, send, receive, connection_success, close, about, ok, closed, log, code, set."},
                "url": {"type": "string", "description": "Case-insensitive URL substring."},
                "method": {"type": "string", "description": "HTTP/WebSocket method (case-insensitive)."},
                "pid": {"type": "integer", "minimum": 0, "description": "Process id."},
                "message_type": {"type": "string", "description": "WebSocket message type: text, binary, close, ping, pong, invalid."},
                "search": {"type": "string", "description": "Case-insensitive JSON substring search across the complete event."},
                "after_id": {"type": "string", "description": "Only events after this id, e.g. se_000001."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 50, "description": "Maximum events."},
                "full": {"type": "boolean", "default": False, "description": "Return complete events including bodies/frames."},
            }
        ),
        annotations=_READ_ONLY,
    ),
    ToolSpec(
        name="sunny_event_get",
        title="Get one SunnyNet Full event",
        description="Return one complete Sunny event (all captured fields, nested request/response bodies, frames, addresses, errors, hold state).",
        input_schema=_object(
            {
                "session_id": {"type": "string", "description": "Sunny session id; omit to use the active Sunny session."},
                "event_id": {"type": "string", "description": "Event id such as se_000001."},
            },
            required=["event_id"],
        ),
        annotations=_READ_ONLY,
    ),
    ToolSpec(
        name="sunny_events_wait",
        title="Wait for a matching SunnyNet Full event",
        description=(
            "Block until a matching new Sunny event arrives in a live Sunny session, then return it complete. "
            "Use after_id from the newest known id. Because held callbacks are visible before release, this "
            "+ sunny_call event actions + sunny_event_release enables live HTTP/WS/WSS/TCP/UDP mutation."
        ),
        input_schema=_object(
            {
                "session_id": {"type": "string", "description": "Sunny session id; omit to use the active Sunny session."},
                "protocol": {"type": "string", "enum": ["http", "websocket", "wss", "tcp", "udp", "script"]},
                "event_type": {"type": "string"},
                "url": {"type": "string"},
                "method": {"type": "string"},
                "pid": {"type": "integer", "minimum": 0},
                "message_type": {"type": "string"},
                "search": {"type": "string"},
                "after_id": {"type": "string", "description": "Ignore events at or before this id."},
                "timeout": {"type": "number", "minimum": 0.05, "maximum": 300, "default": 10.0, "description": "Maximum seconds to wait."},
            }
        ),
        annotations=_READ_ONLY,
    ),
    ToolSpec(
        name="sunny_events_clear",
        title="Clear SunnyNet Full events",
        description="Clear in-memory Sunny events and truncate the session's sunny_events.ndjson journal. Event ids keep increasing.",
        input_schema=_object({"session_id": {"type": "string", "description": "Sunny session id; omit to use the active Sunny session."}}),
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
    ),
    ToolSpec(
        name="sunny_events_export",
        title="Export SunnyNet Full events",
        description="Export full Sunny events as JSON or NDJSON. If output_path is omitted the serialized content is returned; otherwise it is written to output_path on the service host.",
        input_schema=_object(
            {
                "session_id": {"type": "string"},
                "format": {"type": "string", "enum": ["json", "ndjson"], "default": "json"},
                "output_path": {"type": "string", "description": "Optional destination file on the service host."},
                "protocol": {"type": "string", "enum": ["http", "websocket", "wss", "tcp", "udp", "script"]},
                "event_type": {"type": "string"},
                "url": {"type": "string"},
                "method": {"type": "string"},
                "pid": {"type": "integer", "minimum": 0},
                "message_type": {"type": "string"},
                "search": {"type": "string"},
                "after_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 5000},
            }
        ),
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    ),
    ToolSpec(
        name="sunny_script_set",
        title="Set SunnyNet Full script code",
        description=(
            "Set the official SunnyNet Full script code on a running Sunny session (and optionally set its script "
            "page with page). Requires Full SDK script support. Returns the SDK message; script log/code callbacks "
            "are recorded as protocol=script events."
        ),
        input_schema=_object(
            {
                "session_id": {"type": "string"},
                "code": {"type": "string", "description": "SunnyNet Full script code."},
                "page": {"type": "string", "description": "Optional script page (set_script_page)."},
            },
            required=["code"],
        ),
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    ),
    ToolSpec(
        name="sunny_event_release",
        title="Release a held SunnyNet callback",
        description=(
            "Unblock a held Sunny event so its native HTTP/WS/WSS/TCP/UDP callback can continue. Perform any "
            "mutations first with sunny_call target=event. If the event timed out or is not held, returns was_held=false."
        ),
        input_schema=_object(
            {
                "session_id": {"type": "string"},
                "event_id": {"type": "string", "description": "Held event id."},
            },
            required=["event_id"],
        ),
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    ),
    ToolSpec(
        name="sunny_object_create",
        title="Create a SunnyNet SDK auxiliary object",
        description=(
            "Create an official SDK auxiliary object in a Sunny session and return its object_id: "
            "cert_manager (CertManager), http_client (SunnyHTTPClient), or queue (Queue; identifier required). "
            "Call its public methods with sunny_call target=object; release with sunny_object_release."
        ),
        input_schema=_object(
            {
                "session_id": {"type": "string"},
                "kind": {"type": "string", "enum": ["cert_manager", "http_client", "queue"]},
                "identifier": {"type": "string", "description": "Queue identifier (required for kind=queue)."},
            },
            required=["kind"],
        ),
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    ),
    ToolSpec(
        name="sunny_object_release",
        title="Release a SunnyNet SDK auxiliary object",
        description="Release an object created by sunny_object_create and free its native resources.",
        input_schema=_object({"session_id": {"type": "string"}, "object_id": {"type": "string"}}, required=["object_id"]),
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    ),
    ToolSpec(
        name="sunny_call",
        title="Call any SunnyNet official Python SDK method",
        description=(
            "Full-parity generic bridge to the official SunnyNet Python SDK v1.5.2. target=session calls a public "
            "SunnyNet engine method (start/stop route through ProxyLoom lifecycle; set_callback is internal). "
            "target=event calls a method on a captured Sunny event object (object=event|request|response; requires "
            "event_id; HTTP mutations need the event to be held via hold_protocols). target=object calls a "
            "sunny_object_create object (requires object_id). target=tools|tcp_tools|udp_tools|websocket_tools "
            "calls a public utility function. args is a positional array; tag raw bytes as {\"$bytes_text\":\"...\"} "
            "or {\"$bytes_base64\":\"...\"} and pass SDK objects as {\"$object_id\":\"so_...\"}. "
            "Use sunny_catalog for the complete method list and signatures."
        ),
        input_schema=_object(
            {
                "session_id": {"type": "string"},
                "target": {"type": "string", "enum": ["session", "event", "object", "tcp_tools", "udp_tools", "websocket_tools", "tools"]},
                "method": {"type": "string", "description": "Public SDK method/function name."},
                "args": {"type": "array", "items": {}, "default": [], "description": "Positional arguments (JSON values with optional $bytes/$object tags)."},
                "event_id": {"type": "string", "description": "Required when target=event."},
                "object": {"type": "string", "enum": ["event", "request", "response"], "default": "event", "description": "Event sub-object to operate on."},
                "object_id": {"type": "string", "description": "Required when target=object."},
            },
            required=["target", "method"],
        ),
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
    ),
    ToolSpec(
        name="sunny_catalog",
        title="Show the full SunnyNet SDK API catalog",
        description=(
            "Return the complete official SunnyNet Full v1.5.2 Python SDK surface: all public classes and methods "
            "with signatures, all public utility functions, event/protocol names, generic call targets, value tags, "
            "engine version, and notes. Use this to discover every API callable through sunny_call."
        ),
        input_schema=_object({"session_id": {"type": "string", "description": "Optional active Sunny session id."}}),
        annotations=_READ_ONLY,
    ),
]

TOOL_SPECS_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}


def list_tool_specs() -> list[ToolSpec]:
    return list(TOOL_SPECS)


def get_tool_spec(name: str) -> Optional[ToolSpec]:
    return TOOL_SPECS_BY_NAME.get(name)


def validate_tool_arguments(name: str, arguments: Any) -> dict[str, Any]:
    spec = get_tool_spec(name)
    if spec is None:
        raise ToolError("unknown_tool", f"unknown tool: {name}")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ToolError("invalid_arguments", "tool arguments must be a JSON object")
    _validate(spec.input_schema, arguments, "$")
    return arguments


def _validate(schema: dict[str, Any], value: Any, path: str) -> None:
    expected = schema.get("type")
    if expected is not None:
        types = [expected] if isinstance(expected, str) else list(expected)
        if not any(_matches_type(value, t) for t in types):
            raise ToolError(
                "invalid_arguments",
                f"{path}: expected {' or '.join(types)}, got {type(value).__name__}",
            )
    if "enum" in schema and value not in schema["enum"]:
        choices = ", ".join(repr(choice) for choice in schema["enum"])
        raise ToolError("invalid_arguments", f"{path}: must be one of {choices}")
    if _is_number(value):
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolError("invalid_arguments", f"{path}: must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolError("invalid_arguments", f"{path}: must be <= {schema['maximum']}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            _validate(schema["items"], item, f"{path}[{index}]")
    if isinstance(value, dict):
        required = schema.get("required", [])
        for key in required:
            if key not in value:
                raise ToolError("invalid_arguments", f"{path}: missing required property {key!r}")
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                if item is None and key not in required:
                    # Optional null is accepted as omitted; tools treat it that way.
                    continue
                _validate(properties[key], item, f"{path}.{key}")
            elif additional is False:
                raise ToolError("invalid_arguments", f"{path}: unexpected property {key!r}")
            elif isinstance(additional, dict):
                _validate(additional, item, f"{path}.{key}")


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
