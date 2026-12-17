"""Long-running local ProxyLoom service: owns sessions and exposes the tool HTTP API."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urlsplit

from ._version import __version__
from .config import resolve_home
from .httpio import RequestError, read_request
from .operations import OperationService
from .service_client import (
    DEFAULT_API_PORT,
    ENV_TOKEN,
    SERVICE_STATE_NAME,
    TOKEN_FILE_NAME,
    load_dotenv_file,
)
from .tool_specs import ToolError
from .util import atomic_write_json, iso_time, read_json_file

logger = logging.getLogger("proxyloom.service")


def resolve_service_token(
    home: Path,
    *,
    explicit: Optional[str] = None,
    env_file: Optional[str] = None,
) -> str:
    """Choose the service token and persist it to ``<home>/token`` (0600)."""
    dotenv: dict[str, str] = {}
    if env_file:
        dotenv = load_dotenv_file(env_file, required=True)
    else:
        dotenv = load_dotenv_file()
    token = explicit or os.environ.get(ENV_TOKEN) or dotenv.get(ENV_TOKEN)
    token_path = home / TOKEN_FILE_NAME
    if not token:
        try:
            token = token_path.read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    if not token:
        token = secrets.token_urlsafe(32)
    home.mkdir(parents=True, exist_ok=True)
    try:
        token_path.write_text(token + "\n", encoding="utf-8", newline="\n")
        os.chmod(token_path, 0o600)
    except OSError:
        pass
    return token


class ServiceServer:
    """HTTP service exposing the common tool layer on loopback."""

    API_HOST = "127.0.0.1"

    def __init__(
        self,
        *,
        home: Optional[os.PathLike[str] | str] = None,
        api_port: int = DEFAULT_API_PORT,
        token: Optional[str] = None,
        env_file: Optional[str] = None,
        auto_default_proxy: bool = True,
        default_proxy_options: Optional[dict[str, Any]] = None,
    ) -> None:
        self.home = resolve_home(home)
        self.requested_api_port = api_port
        self.explicit_token = token
        self.env_file = env_file
        self.token = ""
        self.auto_default_proxy = auto_default_proxy
        self.default_proxy_options = dict(default_proxy_options or {})
        self.default_session_id: Optional[str] = None
        self.service: Optional[OperationService] = None
        self.api_port = 0
        self.started_at = iso_time()
        self._started_monotonic = time.perf_counter()
        self._server: Optional[asyncio.AbstractServer] = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._stop_event = asyncio.Event()
        self._running = False
        self._state: Optional[dict[str, Any]] = None

    @property
    def api_url(self) -> str:
        return f"http://{self.API_HOST}:{self.api_port}"

    @property
    def state_path(self) -> Path:
        return self.home / SERVICE_STATE_NAME

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> "ServiceServer":
        if self._running:
            return self
        self.home.mkdir(parents=True, exist_ok=True)
        existing = read_json_file(self.state_path)
        if isinstance(existing, dict) and isinstance(existing.get("api_url"), str):
            if existing.get("pid") != os.getpid() and await _probe_health(existing["api_url"], timeout=0.6):
                raise RuntimeError(
                    f"ProxyLoom service is already running at {existing['api_url']} (pid {existing.get('pid')}); "
                    "stop it first or use a different --home/--api-port"
                )
        self.token = resolve_service_token(self.home, explicit=self.explicit_token, env_file=self.env_file)
        service = OperationService(self.home)
        self.service = service
        try:
            self._server = await asyncio.start_server(
                self._on_client, host=self.API_HOST, port=self.requested_api_port, limit=262144
            )
            sockets = self._server.sockets or []
            self.api_port = int(sockets[0].getsockname()[1]) if sockets else self.requested_api_port
            if self.auto_default_proxy:
                result = await asyncio.to_thread(service.start_proxy, **self.default_proxy_options)
                self.default_session_id = result["session"]["session_id"]
        except BaseException:
            await self._cleanup_start_failure()
            raise
        state = {
            "schema": 2,
            "service": "proxyloom",
            "version": __version__,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "home": str(self.home),
            "api_url": self.api_url,
            "api_port": self.api_port,
            "token": self.token,
            "default_session_id": self.default_session_id,
        }
        atomic_write_json(self.state_path, state, mode=0o600)
        self._state = state
        self._running = True
        return self

    async def _cleanup_start_failure(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            with contextlib.suppress(Exception):
                await server.wait_closed()
        service, self.service = self.service, None
        if service is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(service.shutdown)

    async def serve_forever(self) -> None:
        if not self._running:
            await self.start()
        await self._stop_event.wait()

    def request_shutdown(self) -> None:
        self._stop_event.set()

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            with contextlib.suppress(Exception):
                await server.wait_closed()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        service, self.service = self.service, None
        if service is not None:
            await asyncio.to_thread(service.shutdown)
        self._running = False
        self._stop_event.set()
        current = read_json_file(self.state_path)
        if isinstance(current, dict) and current.get("token") == self.token:
            with contextlib.suppress(FileNotFoundError, OSError):
                self.state_path.unlink()
        self._state = None

    def status_dict(self) -> dict[str, Any]:
        assert self.service is not None
        proxies = self.service.list_proxies()
        sunny = self.service.sunny_overview()
        return {
            "running": self._running,
            "service": "proxyloom",
            "version": __version__,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "uptime_ms": round((time.perf_counter() - self._started_monotonic) * 1000, 3),
            "home": str(self.home),
            "api": {"url": self.api_url, "host": self.API_HOST, "port": self.api_port},
            "default_session_id": self.default_session_id,
            "sessions": proxies["sessions"],
            "active_session_id": proxies["active_session_id"],
            "sunny_sessions": sunny["sessions"],
            "active_sunny_session_id": sunny["active_sunny_session_id"],
        }

    # ------------------------------------------------------------------
    # HTTP handling
    # ------------------------------------------------------------------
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
        except Exception:  # noqa: BLE001
            logger.exception("unexpected service API error")
            with contextlib.suppress(Exception):
                await self._send_error(writer, 500, "internal_error", "internal service API error")
        finally:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _handle_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            request = await read_request(reader, writer, 35.0, 4 * 1024 * 1024)
        except RequestError as exc:
            await self._send_error(writer, exc.status, "bad_request", exc.message)
            return
        if request is None:
            return
        parsed = urlsplit(request.target)
        path = parsed.path or "/"
        method = request.method.upper()

        if method == "GET" and path == "/health":
            await self._send_json(
                writer,
                200,
                {"ok": True, "service": "proxyloom", "version": __version__},
            )
            return

        auth = ""
        for name, value in request.headers:
            if name.lower() == "authorization":
                auth = value
                break
        if not hmac.compare_digest(auth, f"Bearer {self.token}"):
            await self._send_error(writer, 401, "unauthorized", "missing or invalid bearer token")
            return

        try:
            if method == "GET" and path == "/v1/status":
                await self._send_json(writer, 200, self.status_dict())
                return

            if method == "GET" and path == "/v1/tools":
                assert self.service is not None
                await self._send_json(writer, 200, {"tools": self.service.list_tools()})
                return

            if method == "POST" and path.startswith("/v1/tools/"):
                name = unquote(path[len("/v1/tools/") :])
                if not name or "/" in name:
                    await self._send_error(writer, 404, "not_found", "tool not found")
                    return
                try:
                    args = json.loads(request.body.decode("utf-8")) if request.body else {}
                except (UnicodeDecodeError, ValueError):
                    await self._send_error(writer, 400, "invalid_json", "request body must be valid JSON")
                    return
                if not isinstance(args, dict):
                    await self._send_error(writer, 400, "invalid_request", "tool arguments must be a JSON object")
                    return
                assert self.service is not None
                try:
                    result = await asyncio.to_thread(self.service.call_tool, name, args)
                except ToolError as exc:
                    await self._send_json(writer, 200, {"ok": False, "tool": name, "error": exc.to_dict()["error"]})
                    return
                except Exception:  # noqa: BLE001
                    logger.exception("tool call failed: %s", name)
                    await self._send_json(
                        writer,
                        200,
                        {
                            "ok": False,
                            "tool": name,
                            "error": {"code": "internal_error", "message": "internal tool error"},
                        },
                    )
                    return
                await self._send_json(writer, 200, {"ok": True, "tool": name, "result": result})
                return

            if method == "POST" and path == "/v1/shutdown":
                await self._send_json(writer, 200, {"ok": True, "stopping": True})
                asyncio.get_running_loop().call_later(0.05, self.request_shutdown)
                return

            if path in ("/v1/status", "/v1/tools", "/v1/shutdown") or path.startswith("/v1/tools/"):
                await self._send_error(writer, 405, "method_not_allowed", f"{method} is not allowed for {path}")
            else:
                await self._send_error(writer, 404, "not_found", f"unknown endpoint: {path}")
        except Exception:  # noqa: BLE001
            logger.exception("service API handler failed")
            with contextlib.suppress(Exception):
                await self._send_error(writer, 500, "internal_error", "internal service API error")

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

    async def _send_error(self, writer: asyncio.StreamWriter, status: int, code: str, message: str) -> None:
        await self._send_json(writer, status, {"ok": False, "error": {"code": code, "message": message}})


async def _probe_health(api_url: str, timeout: float = 0.5) -> bool:
    parsed = urlsplit(api_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    writer: Optional[asyncio.StreamWriter] = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
        writer.write(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        await asyncio.wait_for(writer.drain(), timeout=timeout)
        line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        return line.startswith(b"HTTP/1.1 200")
    except (asyncio.TimeoutError, TimeoutError, OSError, ConnectionError, asyncio.IncompleteReadError):
        return False
    finally:
        if writer is not None:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
