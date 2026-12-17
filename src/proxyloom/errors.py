"""Exceptions raised by the ProxyLoom SDK and daemon helpers."""

from __future__ import annotations


class ProxyLoomError(Exception):
    """Base class for all SDK-facing errors."""


class ProxyNotRunningError(ProxyLoomError):
    """No reachable ProxyLoom control API exists for the selected home."""


class ProxyAPIError(ProxyLoomError):
    """The control API returned an error response."""

    def __init__(self, status: int, message: str, code: str = "api_error") -> None:
        super().__init__(f"control API error ({status} {code}): {message}")
        self.status = status
        self.code = code
        self.message = message


class FlowWaitTimeout(ProxyLoomError):
    """No matching flow arrived before the wait deadline."""

    def __init__(self, timeout: float) -> None:
        super().__init__(f"timed out after {timeout:g}s waiting for a matching flow")
        self.timeout = timeout


class DaemonError(ProxyLoomError):
    """The background proxy process could not be started or stopped."""


class DaemonAlreadyRunning(DaemonError):
    """A live ProxyLoom instance already owns this state directory."""

    def __init__(self, state: dict) -> None:
        super().__init__(
            f"ProxyLoom is already running at {state.get('control_url')} (pid {state.get('pid')})"
        )
        self.state = state


class DaemonStartError(DaemonError):
    """The daemon exited or did not become healthy during startup."""

