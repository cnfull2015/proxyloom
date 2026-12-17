"""Thread-safe in-memory flow store, shared filtering, and NDJSON persistence."""

from __future__ import annotations

import fnmatch
import json
import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .models import Flow


class FlowStore:
    """Stores completed flows in memory (bounded) and mirrors them to NDJSON.

    ``journal_path`` may point at a user-visible capture file (as used by the
    foreground ``proxyloom proxy -w capture.ndjson`` mode). When omitted the
    journal is ``<home>/flows.ndjson``, preserving the original daemon layout.
    """

    def __init__(
        self,
        home: Path,
        max_flows: int = 1000,
        journal_path: Optional[Path] = None,
    ) -> None:
        self.home = Path(home)
        self.max_flows = max_flows
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = (Path(journal_path).expanduser().resolve() if journal_path is not None else self.home / "flows.ndjson")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._flows: "OrderedDict[str, Flow]" = OrderedDict()
        self._counter = 0
        self._listeners: list[Callable[[Flow], None]] = []
        self.captured_total = 0
        self.dropped = 0
        self.cleared_count = 0
        self._file = self.path.open("w", encoding="utf-8", newline="\n")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def add_listener(self, callback: Callable[[Flow], None]) -> None:
        """Register a callback invoked after each flow is stored (not for drops)."""
        with self._lock:
            self._listeners.append(callback)

    def _next_id_locked(self) -> str:
        self._counter += 1
        return f"f_{self._counter:06d}"

    def add(self, flow: Flow) -> Flow:
        with self._lock:
            if not flow.id:
                flow.id = self._next_id_locked()
            if self._file is not None and not self._file.closed:
                self._file.write(json.dumps(flow.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n")
                self._file.flush()
            self._flows[flow.id] = flow
            self.captured_total += 1
            while len(self._flows) > self.max_flows:
                self._flows.popitem(last=False)
                self.dropped += 1
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(flow)
            except Exception:  # noqa: BLE001 - observers must not break recording
                pass
        return flow

    def get(self, flow_id: str) -> Optional[Flow]:
        with self._lock:
            return self._flows.get(flow_id)

    def get_dict(self, flow_id: str) -> Optional[dict[str, Any]]:
        flow = self.get(flow_id)
        return flow.to_dict() if flow is not None else None

    def clear(self) -> int:
        with self._lock:
            count = len(self._flows)
            self._flows.clear()
            self.cleared_count += count
            if self._file is not None and not self._file.closed:
                self._file.seek(0)
                self._file.truncate(0)
                self._file.flush()
            return count

    def query(
        self,
        *,
        kind: Optional[str] = None,
        method: Optional[str] = None,
        host: Optional[str] = None,
        status: Optional[int] = None,
        path: Optional[str] = None,
        search: Optional[str] = None,
        replay_of: Optional[str] = None,
        limit: Optional[int] = None,
        newest_first: bool = True,
    ) -> list[Flow]:
        """Filter in-memory flows using the same semantics as offline files."""
        with self._lock:
            flows = list(self._flows.values())
        return filter_flows(
            flows,
            kind=kind,
            method=method,
            host=host,
            status=status,
            path=path,
            search=search,
            replay_of=replay_of,
            limit=limit,
            newest_first=newest_first,
        )

    def stats(self) -> dict[str, Any]:
        with self._lock:
            flows = list(self._flows.values())
            http_count = sum(1 for f in flows if f.kind == "http")
            return {
                "captured_total": self.captured_total,
                "in_memory": len(flows),
                "dropped": self.dropped,
                "cleared": self.cleared_count,
                "max_flows": self.max_flows,
                "by_kind": {"http": http_count, "tunnel": len(flows) - http_count},
                "journal_path": str(self.path),
            }

    def close(self) -> None:
        with self._lock:
            if self._file is not None and not self._file.closed:
                try:
                    self._file.flush()
                finally:
                    self._file.close()


def filter_flows(
    flows: Iterable[Flow],
    *,
    kind: Optional[str] = None,
    method: Optional[str] = None,
    host: Optional[str] = None,
    status: Optional[int] = None,
    path: Optional[str] = None,
    search: Optional[str] = None,
    replay_of: Optional[str] = None,
    limit: Optional[int] = None,
    newest_first: bool = True,
) -> list[Flow]:
    """Filter any flow sequence with the canonical ProxyLoom query semantics.

    This shared helper backs the live store, the MCP/CLI/SDK common tool layer,
    and offline capture files.
    """
    ordered = list(flows)
    if newest_first:
        ordered.reverse()
    kind_l = kind.lower() if kind else None
    method_u = method.upper() if method else None
    host_l = host.lower() if host else None
    path_l = path.lower() if path else None
    search_l = search.lower() if search else None
    result: list[Flow] = []
    for flow in ordered:
        if kind_l and flow.kind.lower() != kind_l:
            continue
        if method_u and flow.method.upper() != method_u:
            continue
        if host_l and not fnmatch.fnmatch(flow.host.lower(), host_l):
            continue
        if status is not None and flow.status != status:
            continue
        if path_l and path_l not in flow.path.lower():
            continue
        if replay_of is not None and flow.replay_of != replay_of:
            continue
        if search_l and not _matches_search(flow, search_l):
            continue
        result.append(flow)
        if limit is not None and len(result) >= limit:
            break
    return result


def _matches_search(flow: Flow, needle: str) -> bool:
    if needle in flow.url.lower():
        return True
    if flow.kind == "http":
        if needle in flow.request_text.lower() or needle in flow.response_text.lower():
            return True
        for name, value in flow.request_headers.items():
            if needle in name.lower() or needle in value.lower():
                return True
        for name, value in flow.response_headers.items():
            if needle in name.lower() or needle in value.lower():
                return True
    return flow.error is not None and needle in flow.error.lower()
