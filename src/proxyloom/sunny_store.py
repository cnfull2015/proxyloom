"""Thread-safe event store for the SunnyNet Full backend (all protocols)."""

from __future__ import annotations

import json
import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Optional

from .util import iso_time


def summarize_event(event: dict[str, Any]) -> dict[str, Any]:
    """Compact representation used by sunny_events_list."""
    size = event.get("size")
    if size is None:
        if isinstance(event.get("response"), dict):
            size = event["response"].get("body_size")
        elif isinstance(event.get("request"), dict):
            size = event["request"].get("body_size")
        elif event.get("data_size") is not None:
            size = event.get("data_size")
    return {
        "id": event.get("id"),
        "protocol": event.get("protocol"),
        "event_type": event.get("event_type"),
        "event_code": event.get("event_code"),
        "timestamp": event.get("timestamp"),
        "method": event.get("method"),
        "url": event.get("url"),
        "status": event.get("status"),
        "pid": event.get("pid"),
        "theology_id": event.get("theology_id"),
        "message_id": event.get("message_id"),
        "local_addr": event.get("local_addr"),
        "remote_addr": event.get("remote_addr"),
        "message_type": event.get("message_type"),
        "secure": event.get("secure"),
        "size": size,
        "error": event.get("error"),
        "held": bool(event.get("held", False)),
        "released": event.get("released"),
        "hold_expired": bool(event.get("hold_expired", False)),
    }


class SunnyEventStore:
    """Bounded in-memory store with an NDJSON journal (one event per line)."""

    def __init__(self, home: Path, max_events: int = 5000, journal_path: Optional[Path] = None) -> None:
        self.home = Path(home)
        self.max_events = max_events
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = (Path(journal_path) if journal_path is not None else self.home / "sunny_events.ndjson").resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._events: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        self._counter = 0
        self.captured_total = 0
        self.dropped = 0
        self._file = self.path.open("w", encoding="utf-8", newline="\n")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def add(
        self,
        event: dict[str, Any],
        on_registered: Optional[Callable[[str], None]] = None,
        *,
        write_journal: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            self._counter += 1
            event_id = f"se_{self._counter:06d}"
            event["id"] = event_id
            event.setdefault("timestamp", iso_time())
            self._events[event_id] = event
            self.captured_total += 1
            if on_registered is not None:
                # Invoke while holding the store lock so a waiter that sees
                # the event can always release its hold gate.
                on_registered(event_id)
            if write_journal:
                self._write_journal_line(event)
            while len(self._events) > self.max_events:
                self._events.popitem(last=False)
                self.dropped += 1
            return event

    def _write_journal_line(self, event: dict[str, Any]) -> None:
        if self._file is not None and not self._file.closed:
            self._file.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
            self._file.flush()

    def append_journal(self, event: dict[str, Any]) -> None:
        """Write the finalized form of an event (used after a hold completes)."""
        with self._lock:
            self._write_journal_line(event)

    def update(self, event_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        with self._lock:
            event = self._events.get(event_id)
            if event is None:
                return None
            event.update(fields)
            return event

    def get(self, event_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            event = self._events.get(event_id)
            return event

    def clear(self) -> int:
        with self._lock:
            count = len(self._events)
            self._events.clear()
            if self._file is not None and not self._file.closed:
                self._file.seek(0)
                self._file.truncate(0)
                self._file.flush()
            return count

    def query(
        self,
        *,
        protocol: Optional[str] = None,
        event_type: Optional[str] = None,
        url: Optional[str] = None,
        method: Optional[str] = None,
        pid: Optional[int] = None,
        message_type: Optional[str] = None,
        search: Optional[str] = None,
        after_id: Optional[str] = None,
        limit: int = 50,
        newest_first: bool = True,
    ) -> tuple[list[dict[str, Any]], int]:
        with self._lock:
            events = list(self._events.values())
        if newest_first:
            events.reverse()
        protocol_l = protocol.lower() if protocol else None
        event_type_l = event_type.lower() if event_type else None
        url_l = url.lower() if url else None
        method_u = method.upper() if method else None
        message_type_l = message_type.lower() if message_type else None
        search_l = search.lower() if search else None
        after_number = _numeric_suffix(after_id) if after_id else None
        matched: list[dict[str, Any]] = []
        for event in events:
            if protocol_l:
                p = str(event.get("protocol", "")).lower()
                if protocol_l == "websocket":
                    if p not in ("websocket", "wss"):
                        continue
                elif p != protocol_l:
                    continue
            if event_type_l and str(event.get("event_type", "")).lower() != event_type_l:
                continue
            if url_l and url_l not in str(event.get("url", "")).lower():
                continue
            if method_u and str(event.get("method", "")).upper() != method_u:
                continue
            if pid is not None and event.get("pid") != pid:
                continue
            if message_type_l and str(event.get("message_type", "")).lower() != message_type_l:
                continue
            if after_number is not None:
                n = _numeric_suffix(event.get("id"))
                if n is None or n <= after_number:
                    continue
            if search_l and search_l not in json.dumps(event, ensure_ascii=False).lower():
                continue
            matched.append(event)
        total = len(matched)
        return matched[:limit], total

    def stats(self) -> dict[str, Any]:
        with self._lock:
            events = list(self._events.values())
            by_protocol: dict[str, int] = {}
            for event in events:
                p = str(event.get("protocol", "unknown"))
                by_protocol[p] = by_protocol.get(p, 0) + 1
            return {
                "captured_total": self.captured_total,
                "in_memory": len(events),
                "dropped": self.dropped,
                "max_events": self.max_events,
                "by_protocol": by_protocol,
                "journal_path": str(self.path),
            }

    def close(self) -> None:
        with self._lock:
            if self._file is not None and not self._file.closed:
                try:
                    self._file.flush()
                finally:
                    self._file.close()


def _numeric_suffix(value: Any) -> Optional[int]:
    if not isinstance(value, str) or "_" not in value:
        return None
    suffix = value.rsplit("_", 1)[1]
    try:
        return int(suffix)
    except ValueError:
        return None
