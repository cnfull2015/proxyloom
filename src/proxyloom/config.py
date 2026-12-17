"""Configuration and on-disk state locations for ProxyLoom."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

ENV_HOME = "PROXYLOOM_HOME"
DEFAULT_PROXY_HOST = "127.0.0.1"
DEFAULT_PROXY_PORT = 8080
DEFAULT_MAX_BODY_BYTES = 1024 * 1024
DEFAULT_MAX_MESSAGE_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_FLOWS = 1000
DEFAULT_TIMEOUT = 30.0


def resolve_home(home: Optional[Union[str, os.PathLike[str]]] = None) -> Path:
    """Resolve the state directory.

    Precedence: explicit argument, ``PROXYLOOM_HOME``, ``~/.proxyloom``.
    """
    if home is not None and str(home) != "":
        return Path(home).expanduser().resolve()
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".proxyloom").resolve()


@dataclass
class Settings:
    """Runtime settings for a ProxyLoom server instance."""

    home: Path
    proxy_host: str = DEFAULT_PROXY_HOST
    proxy_port: int = DEFAULT_PROXY_PORT
    control_port: int = 0
    https: bool = False
    upstream_verify: bool = True
    upstream_ca_file: Optional[Path] = None
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES
    max_flows: int = DEFAULT_MAX_FLOWS
    timeout: float = DEFAULT_TIMEOUT
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        self.home = Path(self.home).expanduser().resolve()
        if self.upstream_ca_file is not None:
            self.upstream_ca_file = Path(self.upstream_ca_file).expanduser().resolve()

    def validate(self) -> None:
        if not self.proxy_host:
            raise ValueError("proxy_host must not be empty")
        for name, value in (("proxy_port", self.proxy_port), ("control_port", self.control_port)):
            if not isinstance(value, int) or not 0 <= value <= 65535:
                raise ValueError(f"{name} must be an integer between 0 and 65535")
        if self.max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive")
        if self.max_message_bytes < self.max_body_bytes:
            raise ValueError("max_message_bytes must be greater than or equal to max_body_bytes")
        if self.max_flows <= 0:
            raise ValueError("max_flows must be positive")
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        if self.upstream_ca_file is not None and not self.upstream_ca_file.is_file():
            raise ValueError(f"upstream CA file does not exist: {self.upstream_ca_file}")
        if self.log_level.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("log_level must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL")
        if self.proxy_port and self.control_port and self.proxy_port == self.control_port:
            raise ValueError("proxy_port and control_port must differ")

    @property
    def state_path(self) -> Path:
        return self.home / "server.json"

    @property
    def log_path(self) -> Path:
        return self.home / "proxyloom.log"

    @property
    def flows_path(self) -> Path:
        return self.home / "flows.ndjson"

    @property
    def ca_dir(self) -> Path:
        return self.home / "ca"


def state_path(home: Optional[Union[str, os.PathLike[str]]] = None) -> Path:
    return resolve_home(home) / "server.json"

