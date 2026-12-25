"""Wave 1 Batch 28 Sub0 boot dirs, stale cleanup, bounded dedup cache, div-zero & loop.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 1090, 1091, 1092, 1093, 1094.
"""

from __future__ import annotations

import collections
import pathlib
import sys
from typing import Any

# ID 1092: Hard bound on in-memory alert deduplication cache.
MAX_ALERT_DEDUP_KEYS: int = 1000


def ensure_runtime_directories(base_dir: str | pathlib.Path) -> list[str]:
    """Ensure logs/, backups/, and data/ exist safely on fresh boot (ID 1090)."""
    root = pathlib.Path(base_dir)
    created: list[str] = []
    for name in ("logs", "backups", "data"):
        p = root / name
        p.mkdir(parents=True, exist_ok=True)
        created.append(name)
    return created


def purge_expired_buckets(buckets: dict[str, float], now_sec: float) -> int:
    """Purge expired idempotency/rate-limit buckets (expiry <= now_sec) (ID 1091)."""
    expired = [k for k, exp in buckets.items() if float(exp) <= float(now_sec)]
    for k in expired:
        buckets.pop(k, None)
    return len(expired)


class BoundedAlertDedupSet:
    """FIFO/LRU-bounded alert dedup cache capped at 1,000 keys (ID 1092)."""

    def __init__(self, *, max_keys: int = MAX_ALERT_DEDUP_KEYS) -> None:
        self.max_keys = max(1, int(max_keys))
        self._order: collections.deque[str] = collections.deque()
        self._seen: set[str] = set()

    def add_if_new(self, key: str) -> bool:
        clean = str(key).strip()
        if not clean or clean in self._seen:
            return False
        if len(self._seen) >= self.max_keys:
            oldest = self._order.popleft()
            self._seen.discard(oldest)
        self._order.append(clean)
        self._seen.add(clean)
        return True

    def __len__(self) -> int:
        return len(self._seen)


def safe_project_monthly_bill(*, mtd_kwh: float, days_elapsed: float, rate_per_kwh: float = 0.156, days_in_month: int = 30) -> float:
    """Division-by-zero-safe monthly electric bill projection (ID 1093)."""
    if days_elapsed <= 0 or mtd_kwh <= 0:
        return 0.0
    daily_kwh = float(mtd_kwh) / float(days_elapsed)
    return round(daily_kwh * int(days_in_month) * max(0.0, float(rate_per_kwh)), 2)


def recommended_event_loop_policy() -> dict[str, Any]:
    """Use standard Windows ProactorEventLoop cleanly without native uvloop deps (ID 1094)."""
    is_win = sys.platform == "win32"
    return {
        "platform": sys.platform,
        "loop": "ProactorEventLoop" if is_win else "default_selector",
        "requires_native_ext": False,
    }
