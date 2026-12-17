"""In-process embedded ProxySession used by the common tool layer, MCP, new CLI, and SDK."""

from __future__ import annotations

import asyncio
import contextlib
import queue
import threading
from pathlib import Path
from typing import Any, Optional

from .config import (
    DEFAULT_MAX_BODY_BYTES,
    DEFAULT_MAX_FLOWS,
    DEFAULT_MAX_MESSAGE_BYTES,
    DEFAULT_TIMEOUT,
    Settings,
)
from .models import Flow
from .proxy import ProxyEngine
from .server import _connectable_host, format_http_url
from .store import FlowStore
from .tool_specs import ToolError
from .util import iso_time


class ProxySession:
    """A live proxy engine on a dedicated asyncio thread (no daemon/control API).

    The CA lives in the shared root ``home`` so TLS trust survives across
    sessions. The flow journal lives in the per-session directory unless an
    explicit ``journal_path`` is supplied (e.g. ``proxyloom proxy -w file``).
    """

    def __init__(
        self,
        session_id: str,
        root_home: Path,
        session_dir: Path,
        *,
        proxy_host: str = "127.0.0.1",
        proxy_port: int = 0,
        https: bool = False,
        upstream_ca_file: Optional[Path] = None,
        upstream_verify: bool = True,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
        max_flows: int = DEFAULT_MAX_FLOWS,
        timeout: float = DEFAULT_TIMEOUT,
        log_level: str = "INFO",
        journal_path: Optional[Path] = None,
    ) -> None:
        self.session_id = session_id
        self.root_home = Path(root_home).resolve()
        self.session_dir = Path(session_dir).resolve()
        self.settings = Settings(
            home=self.root_home,
            proxy_host=proxy_host,
            proxy_port=proxy_port,
            control_port=0,
            https=https,
            upstream_ca_file=upstream_ca_file,
            upstream_verify=upstream_verify,
            max_body_bytes=max_body_bytes,
            max_message_bytes=max_message_bytes,
            max_flows=max_flows,
            timeout=timeout,
            log_level=log_level,
        )
        self.settings.validate()
        self.created_at = iso_time()
        self.port: Optional[int] = None
        self.proxy_url: Optional[str] = None
        self._store = FlowStore(
            self.session_dir,
            max_flows=max_flows,
            journal_path=journal_path,
        )
        self._flow_queue: "queue.Queue[Flow]" = queue.Queue()
        self._store.add_listener(self._enqueue)
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_async: Optional[asyncio.Event] = None
        self._engine: Optional[ProxyEngine] = None
        self._ready = threading.Event()
        self._startup_error: Optional[BaseException] = None
        self._runtime_error: Optional[BaseException] = None
        self._ca_cert: Optional[str] = None
        self._ca_fingerprint: Optional[str] = None
        self._closed = False

    # ------------------------------------------------------------------
    # Live stream helpers
    # ------------------------------------------------------------------
    def _enqueue(self, flow: Flow) -> None:
        self._flow_queue.put(flow)

    def next_flow(self, timeout: float = 0.05) -> Optional[Flow]:
        """Return the next newly captured Flow from the live queue, if any."""
        try:
            return self._flow_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    @property
    def store(self) -> FlowStore:
        return self._store

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self, wait: float = 10.0) -> "ProxySession":
        if self._thread is not None:
            return self
        if self._closed:
            raise ToolError("session_closed", f"session {self.session_id} is already closed")
        self._thread = threading.Thread(
            target=self._thread_main,
            name=f"proxyloom-{self.session_id}",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(wait):
            with contextlib.suppress(Exception):
                self.stop(timeout=1.0)
            raise ToolError(
                "proxy_start_failed",
                f"proxy session {self.session_id} did not start within {wait:g}s",
            )
        if self._startup_error is not None:
            thread, self._thread = self._thread, None
            if thread is not None:
                thread.join(timeout=2.0)
            self._closed = True
            raise self._wrap_start_error(self._startup_error)
        return self

    @staticmethod
    def _wrap_start_error(exc: BaseException) -> ToolError:
        message = str(exc) or type(exc).__name__
        code = "unavailable" if "cryptography" in message.lower() else "proxy_start_failed"
        return ToolError(code, f"could not start proxy session: {message}")

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        except BaseException as exc:  # noqa: BLE001 - propagate through start()
            self._runtime_error = exc
            if not self._ready.is_set():
                self._startup_error = exc
                self._ready.set()
        finally:
            with contextlib.suppress(Exception):
                loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    async def _serve(self) -> None:
        engine: Optional[ProxyEngine] = None
        try:
            self._stop_async = asyncio.Event()
            engine = ProxyEngine(self.settings, self._store)
            self._engine = engine
            if engine.ca is not None:
                self._ca_cert = str(engine.ca.cert_path)
                self._ca_fingerprint = engine.ca.fingerprint()
            self.port = await engine.start()
            self.proxy_url = format_http_url(
                _connectable_host(self.settings.proxy_host), self.port
            )
            self._ready.set()
            await self._stop_async.wait()
        except BaseException as exc:  # noqa: BLE001 - propagate through start()
            if not self._ready.is_set():
                self._startup_error = exc
                self._ready.set()
            else:
                self._runtime_error = exc
        finally:
            if engine is not None:
                await engine.close()
            else:
                self._store.close()
            self._engine = None
            self.port = None

    def stop(self, timeout: float = 5.0) -> None:
        thread = self._thread
        if thread is None:
            return
        loop, stop_async = self._loop, self._stop_async
        if loop is not None and stop_async is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(stop_async.set)
        thread.join(timeout)
        if thread.is_alive():
            raise ToolError(
                "stop_failed",
                f"proxy session {self.session_id} did not stop within {timeout:g}s",
            )
        self._thread = None
        self._closed = True
        self._engine = None
        self.port = None

    # ------------------------------------------------------------------
    # Operations
    # ------------------------------------------------------------------
    def replay(
        self,
        *,
        flow_id: Optional[str] = None,
        original: Optional[Flow] = None,
        headers: Optional[dict[str, Optional[str]]] = None,
        body: Optional[bytes] = None,
        timeout: Optional[float] = None,
    ) -> Flow:
        engine, loop = self._engine, self._loop
        if engine is None or loop is None or loop.is_closed():
            raise ToolError("session_closed", f"proxy session {self.session_id} is not running")
        if original is None:
            if flow_id is None:
                raise ToolError("flow_not_found", "flow_id is required")
            coro = engine.replay(flow_id, headers=headers, body=body, timeout=timeout)
        else:
            coro = engine.replay_flow(original, headers=headers, body=body, timeout=timeout)
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        control_timeout = (timeout if timeout is not None else self.settings.timeout) + 5.0
        try:
            return future.result(timeout=control_timeout)
        except TimeoutError as exc:
            future.cancel()
            raise ToolError("timeout", f"replay did not finish within {control_timeout:g}s") from exc

    def to_info(self, *, active: bool = False) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "active": active,
            "host": self.settings.proxy_host,
            "port": self.port,
            "proxy_url": self.proxy_url,
            "https": self.settings.https,
            "ca_cert": self._ca_cert,
            "ca_fingerprint_sha256": self._ca_fingerprint,
            "journal_path": str(self._store.path),
            "created_at": self.created_at,
            "stats": self._store.stats(),
            "settings": {
                "https": self.settings.https,
                "upstream_verify": self.settings.upstream_verify,
                "max_body_bytes": self.settings.max_body_bytes,
                "max_message_bytes": self.settings.max_message_bytes,
                "max_flows": self.settings.max_flows,
                "timeout": self.settings.timeout,
            },
        }
