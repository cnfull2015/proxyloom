"""Dependency-free MCP stdio server for ProxyLoom.

The adapter speaks newline-delimited JSON-RPC 2.0 on stdin/stdout and forwards
each tool call as one authenticated HTTP request to the long-running local
ProxyLoom service. Protocol revisions 2025-06-18 and 2025-11-25 are supported
for the initialize/tools surface.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from typing import Any, BinaryIO, Optional

from ._version import __version__
from .service_client import ServiceClient
from .tool_specs import (
    ToolError,
    get_tool_spec,
    list_tool_specs,
    validate_tool_arguments,
)

logger = logging.getLogger("proxyloom.mcp")

LATEST_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18")

SERVER_INSTRUCTIONS = (
    "ProxyLoom is a local HTTP/HTTPS debugging proxy. Use proxy_start to create a session "
    "(port 0 picks a free loopback port; HTTPS is only decrypted when https=true and clients "
    "trust the returned ca_cert). Route the client under test through proxy_url, then use "
    "flows_list, flows_get, or flows_wait to inspect captured exchanges and flows_replay to "
    "send a modified upstream request. Pass after_id from the newest known flow to flows_wait. "
    "flows_list/get/export also accept an offline NDJSON or JSON capture file. Flow bodies are "
    "raw bytes in body_base64 plus decoded body_text/body_json; check body_truncated before "
    "treating a capture as complete. For all-protocol events (HTTP, WebSocket/WSS, TCP, UDP, "
    "script) and the official SunnyNet Full SDK, use sunny_start, sunny_events_list/get/wait, "
    "sunny_catalog and the sunny_* tools; held events are released with sunny_event_release. "
    "Only intercept traffic you are authorized to inspect. Stop sessions you started with "
    "proxy_stop or sunny_stop when finished."
)


class JSONRPCError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class MCPServer:
    """Synchronous MCP message handler plus a thin stdio transport."""

    def __init__(self, service: Optional[ServiceClient] = None) -> None:
        self.service = service or ServiceClient()
        self.protocol_version = LATEST_PROTOCOL_VERSION
        self.initialized = False

    # ------------------------------------------------------------------
    # Protocol
    # ------------------------------------------------------------------
    def handle_message(self, message: Any) -> Optional[dict[str, Any]]:
        """Handle one decoded JSON-RPC message; return a response or None."""
        if isinstance(message, list):
            return _error_response(None, -32600, "JSON-RPC batching is not supported")
        if not isinstance(message, dict):
            return _error_response(None, -32600, "Invalid Request")
        request_id = message.get("id")
        has_id = "id" in message
        if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return _error_response(request_id if has_id else None, -32600, "Invalid Request") if has_id else None
        method = message["method"]
        params = message.get("params")
        if not has_id:
            self._handle_notification(method, params)
            return None
        try:
            result = self._dispatch(method, params)
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except JSONRPCError as exc:
            return _error_response(request_id, exc.code, exc.message, exc.data)
        except Exception:  # noqa: BLE001
            logger.exception("unexpected MCP request error: %s", method)
            return _error_response(request_id, -32603, "Internal error")

    def _handle_notification(self, method: str, params: Any) -> None:
        if method == "notifications/initialized":
            self.initialized = True
        elif method == "notifications/cancelled":
            return
        else:
            logger.debug("ignoring MCP notification %s", method)

    def _dispatch(self, method: str, params: Any) -> dict[str, Any]:
        if method == "initialize":
            return self._initialize(params)
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [spec.to_mcp_tool() for spec in list_tool_specs()]}
        if method == "tools/call":
            return self._tools_call(params)
        raise JSONRPCError(-32601, f"Method not found: {method}")

    def _initialize(self, params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise JSONRPCError(-32602, "initialize params must be an object")
        requested = params.get("protocolVersion")
        if not isinstance(requested, str) or not requested:
            raise JSONRPCError(-32602, "initialize requires protocolVersion")
        negotiated = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        self.protocol_version = negotiated
        self.initialized = True
        return {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {
                "name": "proxyloom",
                "title": "ProxyLoom",
                "version": __version__,
                "description": "Local HTTP/HTTPS debugging proxy tool service",
            },
            "instructions": SERVER_INSTRUCTIONS,
        }

    def _tools_call(self, params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise JSONRPCError(-32602, "tools/call params must be an object")
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise JSONRPCError(-32602, "tools/call requires a tool name")
        if get_tool_spec(name) is None:
            raise JSONRPCError(-32602, f"Unknown tool: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _tool_result(_error_payload("invalid_arguments", "tool arguments must be a JSON object"), True)
        try:
            validate_tool_arguments(name, arguments)
            payload = self.service.call_tool(name, arguments)
            return _tool_result(payload, False)
        except ToolError as exc:
            return _tool_result(exc.to_dict(), True)
        except Exception:  # noqa: BLE001
            logger.exception("unexpected MCP tool failure: %s", name)
            return _tool_result(_error_payload("internal_error", "internal tool adapter error"), True)

    # ------------------------------------------------------------------
    # stdio transport
    # ------------------------------------------------------------------
    def serve_stdio(
        self,
        stdin: Optional[BinaryIO] = None,
        stdout: Optional[BinaryIO] = None,
    ) -> int:
        input_stream = stdin if stdin is not None else getattr(sys.stdin, "buffer", sys.stdin)
        output_stream = stdout if stdout is not None else getattr(sys.stdout, "buffer", sys.stdout)
        write_lock = threading.Lock()
        workers: list[threading.Thread] = []

        def write_response(response: dict[str, Any]) -> None:
            data = (
                json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
            )
            with write_lock:
                try:
                    output_stream.write(data)
                    output_stream.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass

        def worker(message: Any) -> None:
            response = self.handle_message(message)
            if response is not None:
                write_response(response)

        while True:
            line = input_stream.readline()
            if not line:
                break
            if isinstance(line, str):
                line = line.encode("utf-8")
            if not line.strip():
                continue
            try:
                message = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                write_response(_error_response(None, -32700, "Parse error", {"detail": str(exc)}))
                continue
            thread = threading.Thread(
                target=worker,
                args=(message,),
                name="proxyloom-mcp-request",
                daemon=True,
            )
            workers.append(thread)
            thread.start()
            workers = [item for item in workers if item.is_alive()]
        # Let already-dispatched requests finish briefly; long poll tools are
        # daemon threads and must not prevent an MCP client from closing stdin.
        for thread in list(workers):
            thread.join(timeout=2.0)
        return 0


def _error_payload(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def _tool_result(payload: dict[str, Any], is_error: bool) -> dict[str, Any]:
    text = json.dumps(payload, ensure_ascii=False)
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }
    if isinstance(payload, dict):
        result["structuredContent"] = payload
    return result


def _error_response(
    request_id: Any, code: int, message: str, data: Any = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def run_stdio_server(client: Optional[ServiceClient] = None) -> int:
    server = MCPServer(client or ServiceClient())
    return server.serve_stdio()
