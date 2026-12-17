"""Authenticated loopback JSON API for inspecting and controlling a proxy."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hmac
import json
import logging
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote, urlsplit

from ._version import __version__
from .httpio import Request, RequestError, read_request
from .proxy import ProxyEngine, ReplayError
from .store import FlowStore

logger = logging.getLogger("proxyloom.control")


class ControlServer:
    """Small HTTP/1.1 JSON API bound to 127.0.0.1 with bearer-token auth."""

    def __init__(
        self,
        engine: ProxyEngine,
        store: FlowStore,
        token: str,
        status_provider: Callable[[], dict[str, Any]],
        shutdown_callback: Callable[[], None],
        port: int = 0,
    ) -> None:
        self.engine = engine
        self.store = store
        self.token = token
        self.status_provider = status_provider
        self.shutdown_callback = shutdown_callback
        self.requested_port = port
        self.bound_port: Optional[int] = None
        self._server: Optional[asyncio.AbstractServer] = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    async def start(self) -> int:
        self._server = await asyncio.start_server(
            self._on_client, host="127.0.0.1", port=self.requested_port, limit=65536
        )
        sockets = self._server.sockets or []
        self.bound_port = int(sockets[0].getsockname()[1]) if sockets else self.requested_port
        return self.bound_port

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle_connection_safe(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle_connection_safe(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await self._handle_connection(reader, writer)
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError):
            pass
        except Exception:  # noqa: BLE001 - isolate control requests
            logger.exception("unexpected control API error")
            with contextlib.suppress(Exception):
                await self._send_json(
                    writer, 500, {"error": {"code": "internal_error", "message": "internal control API error"}}
                )
        finally:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _handle_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            request = await read_request(reader, writer, 10.0, 2 * 1024 * 1024)
        except RequestError as exc:
            await self._send_error(writer, exc.status, "bad_request", exc.message)
            return
        if request is None:
            return
        try:
            status, payload, should_shutdown = await self._dispatch(request)
        except Exception:  # noqa: BLE001 - unexpected error in a handler
            logger.exception("control API handler failed")
            await self._send_error(writer, 500, "internal_error", "internal control API error")
            return
        await self._send_json(writer, status, payload)
        if should_shutdown:
            asyncio.get_running_loop().call_later(0.05, self.shutdown_callback)

    async def _dispatch(self, request: Request) -> tuple[int, dict[str, Any], bool]:
        parsed = urlsplit(request.target)
        path = parsed.path or "/"
        query = parse_qs(parsed.query, keep_blank_values=True)
        method = request.method.upper()

        if method == "GET" and path == "/health":
            return (
                200,
                {"ok": True, "service": "proxyloom", "version": __version__},
                False,
            )

        auth = ""
        for name, value in request.headers:
            if name.lower() == "authorization":
                auth = value
                break
        if not hmac.compare_digest(auth, f"Bearer {self.token}"):
            return (
                401,
                {"error": {"code": "unauthorized", "message": "missing or invalid bearer token"}},
                False,
            )

        try:
            if method == "GET" and path == "/status":
                return 200, self.status_provider(), False

            if method == "GET" and path == "/flows":
                return 200, self._list_flows(query), False

            if method == "DELETE" and path == "/flows":
                cleared = self.store.clear()
                return 200, {"cleared": cleared}, False

            if method == "GET" and path.startswith("/flows/"):
                flow_id = unquote(path[len("/flows/") :])
                if not flow_id or "/" in flow_id:
                    return 404, self._error(404, "not_found", "flow not found"), False
                flow = self.store.get_dict(flow_id)
                if flow is None:
                    return 404, self._error(404, "flow_not_found", f"flow not found: {flow_id}"), False
                return 200, {"flow": flow}, False

            if method == "POST" and path == "/replay":
                return await self._replay(request)

            if method == "POST" and path == "/shutdown":
                return 200, {"ok": True, "stopping": True}, True

            if path in ("/status", "/flows", "/replay", "/shutdown") or path.startswith("/flows/"):
                return 405, self._error(405, "method_not_allowed", f"{method} is not allowed for {path}"), False
            return 404, self._error(404, "not_found", f"unknown endpoint: {path}"), False
        except ValueError as exc:
            return 400, self._error(400, "invalid_request", str(exc)), False
        except ReplayError as exc:
            return exc.status, self._error(exc.status, "replay_failed", exc.message), False

    @staticmethod
    def _error(status: int, code: str, message: str) -> dict[str, Any]:
        return {"error": {"code": code, "message": message}}

    def _list_flows(self, query: dict[str, list[str]]) -> dict[str, Any]:
        def first(name: str) -> Optional[str]:
            values = query.get(name)
            return values[0] if values else None

        limit_raw = first("limit")
        try:
            limit = 50 if limit_raw is None or limit_raw == "" else int(limit_raw)
        except ValueError as exc:
            raise ValueError("limit must be an integer") from exc
        if not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        status_raw = first("status")
        status: Optional[int] = None
        if status_raw is not None and status_raw != "":
            try:
                status = int(status_raw)
            except ValueError as exc:
                raise ValueError("status must be an integer") from exc
        flows = self.store.query(
            kind=first("kind") or None,
            method=first("method") or None,
            host=first("host") or None,
            status=status,
            path=first("path") or None,
            search=first("search") or None,
            replay_of=first("replay_of"),
            limit=limit,
        )
        full = (first("full") or "").lower() in ("1", "true", "yes")
        return {
            "flows": [flow.to_dict() if full else flow.summary() for flow in flows],
            "returned": len(flows),
            "in_memory": self.store.stats()["in_memory"],
        }

    async def _replay(self, request: Request) -> tuple[int, dict[str, Any], bool]:
        try:
            payload = json.loads(request.body.decode("utf-8")) if request.body else {}
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("request body must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        flow_id = payload.get("id")
        if not isinstance(flow_id, str) or not flow_id:
            raise ValueError("id is required")
        raw_headers = payload.get("headers")
        headers: Optional[dict[str, Optional[str]]] = None
        if raw_headers is not None:
            if not isinstance(raw_headers, dict):
                raise ValueError("headers must be an object")
            headers = {}
            for key, value in raw_headers.items():
                if value is not None and not isinstance(value, (str, int, float)):
                    raise ValueError("header values must be strings or null")
                headers[str(key)] = None if value is None else str(value)
        body: Optional[bytes] = None
        if payload.get("body_base64") is not None:
            if not isinstance(payload["body_base64"], str):
                raise ValueError("body_base64 must be a string")
            try:
                body = base64.b64decode(payload["body_base64"].encode("ascii"), validate=True)
            except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
                raise ValueError("body_base64 is not valid base64") from exc
        timeout = payload.get("timeout")
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise ValueError("timeout must be a number")
            timeout = float(timeout)
        flow = await self.engine.replay(flow_id, headers=headers, body=body, timeout=timeout)
        return 200, {"flow": flow.to_dict()}, False

    async def _send_json(self, writer: asyncio.StreamWriter, status: int, payload: dict[str, Any]) -> None:
        if writer.is_closing():
            return
        from http import HTTPStatus

        try:
            reason = HTTPStatus(status).phrase
        except ValueError:
            reason = "Response"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        writer.write(
            (
                f"HTTP/1.1 {status} {reason}\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                "Cache-Control: no-store\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode("iso-8859-1")
            + body
        )
        await writer.drain()

    async def _send_error(
        self, writer: asyncio.StreamWriter, status: int, code: str, message: str
    ) -> None:
        await self._send_json(writer, status, self._error(status, code, message))
