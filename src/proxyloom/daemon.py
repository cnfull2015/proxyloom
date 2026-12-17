"""Detached background process management for the CLI and ``Proxy`` SDK."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from .config import Settings
from .errors import DaemonAlreadyRunning, DaemonError, DaemonStartError
from .util import read_json_file


def _read_state(settings: Settings) -> Optional[dict[str, Any]]:
    state = read_json_file(settings.state_path)
    return state if isinstance(state, dict) else None


def _health_ok(control_url: str, timeout: float = 0.5) -> bool:
    try:
        parsed = urlsplit(control_url)
        if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            return False
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(control_url.rstrip("/") + "/health", method="GET")
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                return False
            payload = json.loads(response.read().decode("utf-8"))
            return bool(payload.get("ok")) and payload.get("service") == "proxyloom"
    except (OSError, ValueError, urllib.error.URLError, urllib.error.HTTPError):
        return False


def log_tail(path: Path, max_lines: int = 20) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])


def _server_arguments(settings: Settings) -> list[str]:
    args = [
        "run",
        "--home", str(settings.home),
        "--host", settings.proxy_host,
        "--port", str(settings.proxy_port),
        "--control-port", str(settings.control_port),
        "--max-body-bytes", str(settings.max_body_bytes),
        "--max-message-bytes", str(settings.max_message_bytes),
        "--max-flows", str(settings.max_flows),
        "--timeout", str(settings.timeout),
        "--log-level", settings.log_level.upper(),
    ]
    if settings.https:
        args.append("--https")
    if not settings.upstream_verify:
        args.append("--insecure-upstream")
    if settings.upstream_ca_file is not None:
        args += ["--upstream-ca", str(settings.upstream_ca_file)]
    return args


def start_daemon(settings: Settings, wait: float = 10.0) -> dict[str, Any]:
    """Spawn a detached ``proxyloom run`` child and wait for its control API."""
    settings.validate()
    existing = _read_state(settings)
    if existing and isinstance(existing.get("control_url"), str) and _health_ok(existing["control_url"]):
        raise DaemonAlreadyRunning(existing)
    settings.home.mkdir(parents=True, exist_ok=True)
    args = [sys.executable, "-m", "proxyloom", *_server_arguments(settings)]
    env = os.environ.copy()
    package_parent = str(Path(__file__).resolve().parent.parent)
    inherited = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = package_parent + (os.pathsep + inherited if inherited else "")
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    log_path = settings.log_path
    popen_kwargs: dict[str, Any] = {
        "cwd": str(settings.home),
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
                args,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
    except OSError as exc:
        raise DaemonStartError(f"could not launch daemon: {exc}") from exc

    deadline = time.monotonic() + wait
    last_state: Optional[dict[str, Any]] = None
    while time.monotonic() < deadline:
        last_state = _read_state(settings)
        if last_state and last_state.get("pid") == process.pid:
            control_url = last_state.get("control_url", "")
            if isinstance(control_url, str) and _health_ok(control_url, timeout=0.4):
                # Reap the detached child asynchronously. This keeps the Popen
                # object alive until exit so Python does not emit a spurious
                # "subprocess is still running" ResourceWarning when only
                # launching a background daemon.
                threading.Thread(
                    target=process.wait,
                    name="proxyloom-daemon-reaper",
                    daemon=True,
                ).start()
                return last_state
        exit_code = process.poll()
        if exit_code is not None:
            tail = log_tail(log_path)
            raise DaemonStartError(
                f"daemon exited during startup with code {exit_code}."
                + (f"\n--- log tail ---\n{tail}" if tail else "")
            )
        time.sleep(0.05)
    with contextlib.suppress(OSError):
        process.terminate()
    tail = log_tail(log_path)
    raise DaemonStartError(
        f"daemon did not become healthy within {wait:g}s."
        + (f"\n--- log tail ---\n{tail}" if tail else "")
    )


def stop_daemon(settings: Settings, timeout: float = 5.0) -> dict[str, Any]:
    """Ask a running daemon to shut down and wait for its control API to disappear."""
    state = _read_state(settings)
    if not state:
        return {"stopped": False, "reason": "not_running"}
    control_url = state.get("control_url")
    token = state.get("control_token")
    pid = state.get("pid")
    if not isinstance(control_url, str) or not isinstance(token, str):
        return {"stopped": False, "reason": "invalid_state", "pid": pid}
    if not _health_ok(control_url, timeout=0.5):
        # The process is gone and left stale state behind.
        current = _read_state(settings)
        if current and current.get("control_token") == token:
            with contextlib.suppress(OSError):
                settings.state_path.unlink()
        return {"stopped": False, "reason": "not_running", "stale_state_removed": True, "pid": pid}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        control_url.rstrip("/") + "/shutdown",
        data=b"{}",
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with opener.open(request, timeout=2.0) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        raise DaemonError(f"shutdown was rejected with HTTP {exc.code}") from exc
    except (OSError, urllib.error.URLError):
        # The daemon may close the connection immediately after accepting the
        # command. Health polling below decides whether it actually stopped.
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _health_ok(control_url, timeout=0.25):
            current = _read_state(settings)
            if current is None or current.get("control_token") != token:
                return {"stopped": True, "pid": pid}
        time.sleep(0.05)
    if not _health_ok(control_url, timeout=0.25):
        # Control API is gone but the child did not finish deleting its state
        # in time. Only remove the file if it is still the same instance.
        current = _read_state(settings)
        if current is not None and current.get("control_token") == token:
            with contextlib.suppress(OSError):
                settings.state_path.unlink()
        return {"stopped": True, "pid": pid}
    raise DaemonError(f"daemon did not stop within {timeout:g}s (pid {pid})")
