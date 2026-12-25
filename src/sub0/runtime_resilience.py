"""Sub0 runtime resilience helpers: graceful SQLite WAL checkpoint & OpenRouter limiter.

Pure stdlib only. Zero paid API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 221, 222, 226.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any, Callable


def graceful_sqlite_shutdown_checkpoint(conn: sqlite3.Connection) -> dict[str, Any]:
    """Run WAL checkpoint PASSIVE cleanly before closing SQLite connection (ID 221)."""
    cur = conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
    row = cur.fetchone()
    busy, log_frames, checkpointed = (int(row[0]), int(row[1]), int(row[2])) if row else (0, 0, 0)
    return {
        "busy": busy,
        "log_frames": log_frames,
        "checkpointed_frames": checkpointed,
        "ok": busy == 0,
    }


class OpenRouterTokenBucket:
    """Thread-safe 18 RPM / >=3.4s spacing limiter preventing 429 retry storms (ID 222)."""

    def __init__(
        self,
        *,
        rpm_limit: int = 18,
        min_spacing_sec: float = 3.4,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rpm_limit = max(1, int(rpm_limit))
        self.min_spacing_sec = max(0.0, float(min_spacing_sec))
        self._now = now_fn
        self._lock = threading.Lock()
        self._last_ts: float | None = None
        self._window_hits: list[float] = []

    def try_acquire(self) -> tuple[bool, float]:
        now = float(self._now())
        with self._lock:
            self._window_hits = [t for t in self._window_hits if (now - t) < 60.0]
            if self._last_ts is not None:
                elapsed = now - self._last_ts
                if elapsed + 1e-9 < self.min_spacing_sec:
                    return False, round(self.min_spacing_sec - elapsed, 3)
            if len(self._window_hits) >= self.rpm_limit:
                retry_after = 60.0 - (now - self._window_hits[0])
                return False, round(max(0.0, retry_after), 3)
            self._last_ts = now
            self._window_hits.append(now)
            return True, 0.0


class PeriodicWalCheckpointer:
    """Schedules PRAGMA wal_checkpoint(PASSIVE) at most once every 15 minutes (ID 226)."""

    def __init__(
        self,
        *,
        interval_sec: float = 900.0,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval_sec = max(1.0, float(interval_sec))
        self._now = now_fn
        self._last_run: float | None = None

    def maybe_checkpoint(self, conn: sqlite3.Connection) -> dict[str, Any]:
        now = float(self._now())
        if self._last_run is not None and (now - self._last_run) < self.interval_sec:
            return {"ran": False, "next_in_sec": round(self.interval_sec - (now - self._last_run), 2)}
        result = graceful_sqlite_shutdown_checkpoint(conn)
        self._last_run = now
        return {"ran": True, **result}
