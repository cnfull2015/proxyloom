"""Configuration discovery and thin HTTP client for the local ProxyLoom service.

Used by the one-shot CLI, MCP stdio adapter, and Python SDK. Each client call is
one authenticated HTTP request to the long-running ``proxyloom serve`` process.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from .tool_specs import ToolError, validate_tool_arguments
from .util import read_json_file

DEFAULT_API_PORT = 18788
DEFAULT_API_URL = f"http://127.0.0.1:{DEFAULT_API_PORT}"
ENV_HOME = "PROXYLOOM_HOME"
ENV_API_URL = "PROXYLOOM_API_URL"
ENV_TOKEN = "PROXYLOOM_TOKEN"
ENV_ENV_FILE = "PROXYLOOM_ENV_FILE"
SERVICE_STATE_NAME = "service.json"
TOKEN_FILE_NAME = "token"


@dataclass(frozen=True)
class ClientConfig:
    api_url: str
    token: Optional[str]
    home: Path


def load_dotenv_file(path: Optional[Union[str, os.PathLike[str]]] = None, *, required: bool = False) -> dict[str, str]:
    """Read simple KEY=VALUE lines from a .env file without changing os.environ."""
    if path is None:
        candidate = Path.cwd() / ".env"
        if not candidate.is_file():
            return {}
        target = candidate
    else:
        target = Path(path).expanduser()
        if not target.is_file():
            if required:
                raise ToolError("config_error", f"env file not found: {target}")
            return {}
    values: dict[str, str] = {}
    try:
        text = target.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ToolError("config_error", f"could not read env file {target}: {exc}") from exc
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            quote = value[0]
            value = value[1:-1]
            if quote == '"':
                value = (
                    value.replace("\\n", "\n")
                    .replace("\\r", "\r")
                    .replace("\\t", "\t")
                    .replace('\\"', '"')
                    .replace("\\\\", "\\")
                )
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def _dotenv(env_file: Optional[Union[str, os.PathLike[str]]] = None) -> dict[str, str]:
    explicit = env_file if env_file is not None else os.environ.get(ENV_ENV_FILE)
    if explicit:
        return load_dotenv_file(explicit, required=True)
    return load_dotenv_file()


def _normalize_api_url(url: str) -> str:
    value = str(url).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ToolError("config_error", f"invalid ProxyLoom API URL: {url!r}")
    return value


def read_service_state(home: Union[str, os.PathLike[str]]) -> Optional[dict[str, Any]]:
    state = read_json_file(Path(home).expanduser() / SERVICE_STATE_NAME)
    return state if isinstance(state, dict) else None


def resolve_client_config(
    *,
    home: Optional[Union[str, os.PathLike[str]]] = None,
    api_url: Optional[str] = None,
    token: Optional[str] = None,
    env_file: Optional[Union[str, os.PathLike[str]]] = None,
) -> ClientConfig:
    """Resolve CLI/MCP/SDK connection settings.

    Priority: explicit argument > process environment > .env > service.json >
    default loopback URL. A token is required only for authenticated calls.
    """
    dotenv = _dotenv(env_file)

    def setting(name: str) -> Optional[str]:
        if name in os.environ and os.environ[name] != "":
            return os.environ[name]
        value = dotenv.get(name)
        return value if value not in (None, "") else None

    raw_home = home or setting(ENV_HOME)
    home_path = (
        Path(raw_home).expanduser().resolve()
        if raw_home
        else (Path.home() / ".proxyloom").resolve()
    )
    state = read_service_state(home_path) or {}
    env_url = setting(ENV_API_URL)
    state_url = state.get("api_url") if isinstance(state.get("api_url"), str) else None
    resolved_url = _normalize_api_url(api_url or env_url or state_url or DEFAULT_API_URL)

    resolved_token = token or setting(ENV_TOKEN)
    if not resolved_token:
        state_token = state.get("token") if isinstance(state.get("token"), str) else None
        same_as_state = not env_url or (state_url and _normalize_api_url(state_url) == resolved_url)
        if state_token and same_as_state:
            resolved_token = state_token
        elif not env_url or resolved_url == DEFAULT_API_URL:
            token_path = home_path / TOKEN_FILE_NAME
            try:
                file_token = token_path.read_text(encoding="utf-8").strip()
            except OSError:
                file_token = ""
            if file_token:
                resolved_token = file_token
    return ClientConfig(api_url=resolved_url, token=resolved_token, home=home_path)


class ServiceClient:
    """Thin authenticated JSON client for ``proxyloom serve``."""

    def __init__(
        self,
        *,
        home: Optional[Union[str, os.PathLike[str]]] = None,
        api_url: Optional[str] = None,
        token: Optional[str] = None,
        env_file: Optional[Union[str, os.PathLike[str]]] = None,
        timeout: float = 30.0,
    ) -> None:
        self.config = resolve_client_config(
            home=home, api_url=api_url, token=token, env_file=env_file
        )
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @property
    def api_url(self) -> str:
        return self.config.api_url

    def _auth_headers(self) -> dict[str, str]:
        if not self.config.token:
            raise ToolError(
                "service_not_configured",
                "no ProxyLoom service token found. Start the service with 'proxyloom serve' "
                "(writes service.json/token in the state directory) or set PROXYLOOM_TOKEN "
                "and PROXYLOOM_API_URL (or a .env file).",
            )
        return {"Authorization": f"Bearer {self.config.token}"}

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[Mapping[str, Any]] = None,
        auth: bool = True,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        url = self.config.api_url + path
        headers = {"Accept": "application/json"}
        if auth:
            headers.update(self._auth_headers())
        data: Optional[bytes] = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=timeout or self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else {}
            except (ValueError, UnicodeDecodeError):
                payload = {}
            error = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(error, dict):
                raise ToolError(
                    str(error.get("code", "http_error")),
                    str(error.get("message", f"HTTP {exc.code}")),
                    details=error.get("details"),
                ) from exc
            if exc.code == 401:
                raise ToolError(
                    "unauthorized",
                    "ProxyLoom service rejected the token; check PROXYLOOM_TOKEN or service.json",
                ) from exc
            raise ToolError("http_error", f"ProxyLoom service returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise ToolError(
                "service_unavailable",
                f"ProxyLoom service is not reachable at {self.config.api_url}. "
                "Start it with 'proxyloom serve' and check PROXYLOOM_API_URL/PROXYLOOM_TOKEN "
                f"or .env (details: {exc}).",
            ) from exc
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError) as exc:
            raise ToolError("invalid_response", "ProxyLoom service returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise ToolError("invalid_response", "ProxyLoom service returned a non-object JSON response")
        return payload

    # ------------------------------------------------------------------
    # Service endpoints
    # ------------------------------------------------------------------
    def health(self, timeout: float = 1.5) -> dict[str, Any]:
        return self._request("GET", "/health", auth=False, timeout=timeout)

    def is_running(self) -> bool:
        try:
            payload = self.health(timeout=0.7)
            return bool(payload.get("ok")) and payload.get("service") == "proxyloom"
        except ToolError:
            return False

    def status(self, timeout: float = 5.0) -> dict[str, Any]:
        return self._request("GET", "/v1/status", timeout=timeout)

    def list_tools(self, timeout: float = 5.0) -> list[dict[str, Any]]:
        payload = self._request("GET", "/v1/tools", timeout=timeout)
        tools = payload.get("tools")
        if not isinstance(tools, list):
            raise ToolError("invalid_response", "tools response is missing a tools array")
        return tools

    def call_tool(self, name: str, arguments: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        """Validate locally and execute one tool via a single HTTP POST."""
        args = dict(arguments or {})
        validate_tool_arguments(name, args)
        wait_timeout = args.get("timeout")
        timeout = self.timeout
        if name in ("flows_wait", "flows_replay", "sunny_events_wait"):
            default_wait = 10.0 if name in ("flows_wait", "sunny_events_wait") else float(self.timeout)
            expected = float(wait_timeout) if isinstance(wait_timeout, (int, float)) and not isinstance(wait_timeout, bool) else default_wait
            timeout = max(timeout, expected + 15.0)
        path = "/v1/tools/" + urllib.parse.quote(name, safe="")
        payload = self._request("POST", path, body=args, timeout=timeout)
        if payload.get("ok") is True and isinstance(payload.get("result"), dict):
            return payload["result"]
        error = payload.get("error")
        if isinstance(error, dict):
            raise ToolError(
                str(error.get("code", "tool_error")),
                str(error.get("message", "tool execution failed")),
                details=error.get("details"),
            )
        raise ToolError("invalid_response", "tool response is missing ok/result fields")

    def shutdown(self, timeout: float = 5.0) -> dict[str, Any]:
        return self._request("POST", "/v1/shutdown", body={}, timeout=timeout)


def wait_for_service(client: ServiceClient, timeout: float = 10.0, stop_event: Any = None) -> dict[str, Any]:
    """Poll health then return authenticated status; used by ``proxyloom start``."""
    deadline = time.monotonic() + timeout
    while True:
        if client.is_running():
            try:
                return client.status(timeout=2.0)
            except ToolError as exc:
                if exc.code not in ("service_unavailable", "unauthorized", "service_not_configured"):
                    raise
        if stop_event is not None and stop_event.is_set():
            raise ToolError("start_failed", "service exited during startup")
        if time.monotonic() >= deadline:
            raise ToolError("start_failed", f"ProxyLoom service did not become ready within {timeout:g}s")
        time.sleep(0.1)
