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


def wait_for_interface_ready(
    check_fn: Callable[[], bool],
    *,
    max_wait_sec: float = 45.0,
    interval_sec: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Startup dependency wait loop (up to 45s / 2s retries) for Tailscale boot race (ID 223)."""
    max_w = max(0.0, float(max_wait_sec))
    step = max(0.1, float(interval_sec))
    elapsed = 0.0
    attempts = 0
    while True:
        attempts += 1
        if check_fn():
            return {"ready": True, "attempts": attempts, "elapsed_sec": round(elapsed, 2)}
        if elapsed >= max_w:
            return {"ready": False, "attempts": attempts, "elapsed_sec": round(elapsed, 2)}
        sleep_fn(step)
        elapsed += step


class PerIpSlidingWindowLimiter:
    """In-memory per-IP 30 req/min sliding window limiter for mutating routes (ID 315)."""

    def __init__(
        self,
        *,
        max_requests_per_min: int = 30,
        window_sec: float = 60.0,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_requests = max(1, int(max_requests_per_min))
        self.window_sec = max(1.0, float(window_sec))
        self._now = now_fn
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}

    def allow(self, ip: str) -> tuple[bool, int]:
        key = str(ip or "unknown").strip()
        now = float(self._now())
        cutoff = now - self.window_sec
        with self._lock:
            recent = [t for t in self._hits.get(key, []) if t > cutoff]
            if len(recent) >= self.max_requests:
                self._hits[key] = recent
                return False, 0
            recent.append(now)
            self._hits[key] = recent
            return True, self.max_requests - len(recent)
