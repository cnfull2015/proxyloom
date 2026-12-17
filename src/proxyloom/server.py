"""Composition root for a running ProxyLoom instance."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from typing import Any, Optional
from urllib.parse import urlsplit

from ._version import __version__
from .config import Settings
from .control import ControlServer
from .proxy import ProxyEngine
from .store import FlowStore
from .util import atomic_write_json, iso_time, new_token, read_json_file

logger = logging.getLogger("proxyloom.server")


def _connectable_host(host: str) -> str:
    if host in ("0.0.0.0", ""):
        return "127.0.0.1"
    if host in ("::", "[::]"):
        return "::1"
    return host


def format_http_url(host: str, port: int) -> str:
    display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"http://{display_host}:{port}"


class ProxyServer:
    """Async server facade used by ``proxyloom run`` and embedders."""

    def __init__(self, settings: Settings) -> None:
        settings.validate()
        self.settings = settings
        self.started_at = iso_time()
        self._started_monotonic = time.perf_counter()
        self.token = new_token()
        self.store: Optional[FlowStore] = None
        self.engine: Optional[ProxyEngine] = None
        self.control: Optional[ControlServer] = None
        self.proxy_port = 0
        self.control_port = 0
        self._stop_event = asyncio.Event()
        self._state: Optional[dict[str, Any]] = None
        self._running = False

    @property
    def proxy_url(self) -> str:
        return format_http_url(_connectable_host(self.settings.proxy_host), self.proxy_port)

    @property
    def control_url(self) -> str:
        return f"http://127.0.0.1:{self.control_port}"

    async def start(self) -> "ProxyServer":
        if self._running:
            return self
        await self._ensure_no_live_instance()
        settings = self.settings
        settings.home.mkdir(parents=True, exist_ok=True)
        store = FlowStore(settings.home, settings.max_flows)
        self.store = store
        try:
            engine = ProxyEngine(settings, store)
            self.engine = engine
            self.proxy_port = await engine.start()
            control = ControlServer(
                engine,
                store,
                token=self.token,
                status_provider=self.status_dict,
                shutdown_callback=self.request_shutdown,
                port=settings.control_port,
            )
            self.control = control
            self.control_port = await control.start()
        except BaseException:
            await self._cleanup_components()
            raise

        ca_cert: Optional[str] = None
        ca_fingerprint: Optional[str] = None
        if engine.ca is not None:
            ca_cert = str(engine.ca.cert_path)
            ca_fingerprint = engine.ca.fingerprint()
        state: dict[str, Any] = {
            "schema": 1,
            "service": "proxyloom",
            "version": __version__,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "home": str(settings.home),
            "proxy_host": settings.proxy_host,
            "proxy_url": self.proxy_url,
            "proxy_port": self.proxy_port,
            "control_url": self.control_url,
            "control_port": self.control_port,
            "control_token": self.token,
            "https": settings.https,
            "ca_cert": ca_cert,
            "ca_fingerprint_sha256": ca_fingerprint,
            "log_path": str(settings.log_path),
        }
        atomic_write_json(settings.state_path, state, mode=0o600)
        self._state = state
        self.started_at = state["started_at"]
        self._running = True
        return self

    async def _ensure_no_live_instance(self) -> None:
        existing = read_json_file(self.settings.state_path)
        if not isinstance(existing, dict):
            return
        if existing.get("pid") == os.getpid() and existing.get("control_token") == self.token:
            return
        control_url = existing.get("control_url")
        if isinstance(control_url, str) and await _probe_health(control_url, timeout=0.7):
            raise RuntimeError(
                f"ProxyLoom is already running at {control_url} (pid {existing.get('pid')}); "
                "use that instance or stop it first"
            )

    def status_dict(self) -> dict[str, Any]:
        settings = self.settings
        store = self.store
        stats = store.stats() if store is not None else {}
        ca_info: dict[str, Any] = {"enabled": settings.https, "ca_cert": None, "ca_fingerprint_sha256": None}
        if self._state is not None:
            ca_info = {
                "enabled": settings.https,
                "ca_cert": self._state.get("ca_cert"),
                "ca_fingerprint_sha256": self._state.get("ca_fingerprint_sha256"),
            }
        return {
            "running": self._running,
            "service": "proxyloom",
            "version": __version__,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "uptime_ms": round((time.perf_counter() - self._started_monotonic) * 1000, 3),
            "home": str(settings.home),
            "proxy": {
                "host": settings.proxy_host,
                "port": self.proxy_port,
                "url": self.proxy_url,
            },
            "control": {"url": self.control_url},
            "https": ca_info,
            "stats": stats,
            "settings": {
                "max_body_bytes": settings.max_body_bytes,
                "max_message_bytes": settings.max_message_bytes,
                "max_flows": settings.max_flows,
                "timeout": settings.timeout,
                "upstream_verify": settings.upstream_verify,
            },
            "log_path": str(settings.log_path),
        }

    async def serve_forever(self) -> None:
        if not self._running:
            await self.start()
        await self._stop_event.wait()

    def request_shutdown(self) -> None:
        self._stop_event.set()

    async def stop(self) -> None:
        await self._cleanup_components()
        self._running = False
        self._stop_event.set()
        state_path = self.settings.state_path
        current = read_json_file(state_path)
        if isinstance(current, dict) and current.get("control_token") == self.token:
            with contextlib.suppress(FileNotFoundError, OSError):
                state_path.unlink()
        self._state = None

    async def _cleanup_components(self) -> None:
        control, self.control = self.control, None
        if control is not None:
            with contextlib.suppress(Exception):
                await control.close()
        engine, self.engine = self.engine, None
        if engine is not None:
            with contextlib.suppress(Exception):
                await engine.close()
        store, self.store = self.store, None
        if store is not None:
            with contextlib.suppress(Exception):
                store.close()

    async def __aenter__(self) -> "ProxyServer":
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.stop()


async def _probe_health(control_url: str, timeout: float = 0.5) -> bool:
    parsed = urlsplit(control_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    writer: Optional[asyncio.StreamWriter] = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
        writer.write(
            b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
        )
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
