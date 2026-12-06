# SPDX-License-Identifier: GPL-3.0-only
"""The bridge's state, shared with the tray icon (another thread)."""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace


@dataclass(frozen=True)
class Snapshot:
    mitcad_running: bool = False    # a MitCad process runs
    mitcad_connected: bool = False  # the bridge is connected to MitCad's live channel
    rotatrix_connected: bool = False
    error: str | None = None


@dataclass
class Status:
    """Thread-safe holder; listeners run on the thread that made the change."""

    _snapshot: Snapshot = field(default_factory=Snapshot)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _listeners: list[Callable[[Snapshot], None]] = field(default_factory=list)

    def get(self) -> Snapshot:
        with self._lock:
            return self._snapshot

    def update(self, **changes) -> None:
        with self._lock:
            new = replace(self._snapshot, **changes)
            if new == self._snapshot:
                return
            self._snapshot = new
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(new)
            except Exception:
                pass

    def subscribe(self, listener: Callable[[Snapshot], None]) -> None:
        with self._lock:
            self._listeners.append(listener)
