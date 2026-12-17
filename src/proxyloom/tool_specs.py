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
