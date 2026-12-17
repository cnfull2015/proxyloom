"""Detached start/stop helpers for the long-running ``proxyloom serve`` process."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .config import resolve_home
from .daemon import log_tail
from .service_client import (
    DEFAULT_API_PORT,
    ENV_TOKEN,
    ServiceClient,
    read_service_state,
)
from .tool_specs import ToolError


def build_serve_arguments(
    *,
    home: Path,
    api_port: int = DEFAULT_API_PORT,
    proxy_host: str = "127.0.0.1",
    proxy_port: int = 8080,
    https: bool = False,
    upstream_ca_file: Optional[str] = None,
    insecure_upstream: bool = False,
    max_body_bytes: int = 1024 * 1024,
    max_message_bytes: int = 16 * 1024 * 1024,
    max_flows: int = 1000,
    timeout: float = 30.0,
    log_level: str = "INFO",
    auto_default_proxy: bool = True,
    env_file: Optional[str] = None,
) -> list[str]:
    args = ["serve", "--home", str(home), "--api-port", str(api_port), "--proxy-host", proxy_host,
            "--proxy-port", str(proxy_port), "--max-body-bytes", str(max_body_bytes),
            "--max-message-bytes", str(max_message_bytes), "--max-flows", str(max_flows),
            "--timeout", str(timeout), "--log-level", log_level.upper()]
    if env_file:
        args += ["--env-file", str(Path(env_file).expanduser().resolve())]
    if https:
        args.append("--https")
    if upstream_ca_file:
        args += ["--upstream-ca", str(Path(upstream_ca_file).expanduser().resolve())]
    if insecure_upstream:
        args.append("--insecure-upstream")
    if not auto_default_proxy:
        args.append("--no-default-proxy")
    return args


def start_service_daemon(
    *,
    home: Optional[os.PathLike[str] | str] = None,
    token: Optional[str] = None,
    wait: float = 15.0,
    **options: Any,
) -> dict[str, Any]:
    """Launch ``proxyloom serve`` detached and wait for its API to become ready."""
    home_path = resolve_home(home)
    home_path.mkdir(parents=True, exist_ok=True)
    existing = read_service_state(home_path)
    if existing and isinstance(existing.get("api_url"), str):
        probe = ServiceClient(api_url=existing["api_url"], token=existing.get("token"))
        if probe.is_running():
            raise ToolError(
                "already_running",
                f"ProxyLoom service is already running at {existing['api_url']} (pid {existing.get('pid')})",
            )
    args = build_serve_arguments(home=home_path, **options)
    env = os.environ.copy()
    if token:
        env[ENV_TOKEN] = token
    package_parent = str(Path(__file__).resolve().parent.parent)
    inherited = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = package_parent + (os.pathsep + inherited if inherited else "")
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    log_path = home_path / "proxyloom-service.log"
    popen_kwargs: dict[str, Any] = {
        "cwd": str(Path.cwd()),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True
    try:
        with log_path.open("ab") as log_file:
            process = subprocess.Popen(
                [sys.executable, "-m", "proxyloom", *args],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
    except OSError as exc:
        raise ToolError("start_failed", f"could not launch ProxyLoom service: {exc}") from exc

    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        code = process.poll()
        if code is not None:
            tail = log_tail(log_path)
            raise ToolError(
                "start_failed",
                f"ProxyLoom service exited during startup with code {code}. "
                f"See {log_path}." + (f"\n--- log tail ---\n{tail}" if tail else ""),
            )
        state = read_service_state(home_path)
        if state and state.get("pid") == process.pid and isinstance(state.get("api_url"), str):
            probe = ServiceClient(api_url=state["api_url"], token=state.get("token"), home=home_path)
            if probe.is_running():
                try:
                    status = probe.status(timeout=3.0)
                except ToolError:
                    time.sleep(0.1)
                    continue
                threading.Thread(
                    target=process.wait,
                    name="proxyloom-service-reaper",
                    daemon=True,
                ).start()
                return status
        time.sleep(0.1)
    with contextlib.suppress(OSError):
        process.terminate()
    tail = log_tail(log_path)
    raise ToolError(
        "start_failed",
        f"ProxyLoom service did not become ready within {wait:g}s. See {log_path}."
        + (f"\n--- log tail ---\n{tail}" if tail else ""),
    )


def stop_service_daemon(client: ServiceClient, timeout: float = 5.0) -> dict[str, Any]:
    """Ask a running service to stop and wait for health to disappear."""
    if not client.is_running():
        return {"stopped": False, "reason": "not_running"}
    try:
        client.shutdown()
    except ToolError as exc:
        if exc.code == "service_unavailable":
            return {"stopped": False, "reason": "not_running"}
        raise
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not client.is_running():
            return {"stopped": True}
        time.sleep(0.05)
    raise ToolError("stop_failed", f"ProxyLoom service did not stop within {timeout:g}s")
