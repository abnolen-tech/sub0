"""Wave 1 Batch 14 Sub0 context guard, AMD driver, dep audit, UTC, failover, async lock & idempotency.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 611, 612, 613, 614, 615, 616, 617.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import pathlib
import re
import time
import tomllib
import uuid
from typing import Any, Callable, Iterable, Mapping

# ID 611: Maximum FTS5 context tokens sent to Qwen4.
QWEN4_MAX_CONTEXT_TOKENS: int = 6000
# ID 612: Pinned AMD Adrenalin driver version for RX 7900 XTX stability.
PINNED_ADRENALIN_VERSION: str = "26.11.2"
# ID 613: Disallowed dead scraping/automation dependencies.
DISALLOWED_DEPS: frozenset[str] = frozenset({"selenium", "playwright", "scrapy", "beautifulsoup4", "bs4"})
# ID 617: Default TTL for X-Idempotency-Key response cache (seconds).
IDEMPOTENCY_TTL_SEC: float = 60.0

_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)")


def _estimate_tokens(text: str) -> int:
    # Conservative 4 chars/token heuristic (pure stdlib, fast offline).
    return max(0, (len(text) + 3) // 4)


def truncate_fts_context_to_tokens(
    chunks: Iterable[str],
    *,
    max_tokens: int = QWEN4_MAX_CONTEXT_TOKENS,
) -> dict[str, Any]:
    """Truncate retrieved FTS5 chunks cleanly to <= max_tokens before calling llama-server (ID 611)."""
    budget = max(1, int(max_tokens))
    kept: list[str] = []
    used = 0
    truncated = False
    for raw in chunks:
        chunk = str(raw).strip()
        if not chunk:
            continue
        cost = _estimate_tokens(chunk)
        if used + cost <= budget:
            kept.append(chunk)
            used += cost
        else:
            remaining_chars = max(0, (budget - used) * 4)
            if remaining_chars > 32:
                kept.append(chunk[:remaining_chars].rstrip())
                used += _estimate_tokens(kept[-1])
            truncated = True
            break
    return {
        "chunks": kept,
        "estimated_tokens": used,
        "max_tokens": budget,
        "truncated": truncated,
    }


def evaluate_amd_driver_snapshot(
    detected_version: str | None,
    *,
    pinned_version: str = PINNED_ADRENALIN_VERSION,
) -> dict[str, Any]:
    """Record AMD driver version and alert immediately if Windows Update drifted it (ID 612)."""
    clean = str(detected_version or "").strip()
    pinned = str(pinned_version).strip()
    ok = bool(clean) and clean == pinned
    return {
        "driver_version": clean or "unknown",
        "pinned_version": pinned,
        "drift_alert": not ok,
        "message": f"AMD Adrenalin {clean} pinned" if ok else f"Driver drift: {clean or 'missing'} != {pinned}",
    }


def audit_pyproject_dependencies(pyproject_path: str | pathlib.Path) -> dict[str, Any]:
    """Audit pyproject.toml ensuring dead scraper deps are absent (ID 613)."""
    data = tomllib.loads(pathlib.Path(pyproject_path).read_text(encoding="utf-8"))
    deps = list(data.get("project", {}).get("dependencies", []))
    found_bad: list[str] = []
    parsed_names: list[str] = []
    for entry in deps:
        m = _DEP_NAME_RE.match(str(entry))
        if not m:
            continue
        name = m.group(1).lower()
        parsed_names.append(name)
        if name in DISALLOWED_DEPS:
            found_bad.append(name)
    return {
        "ok": len(found_bad) == 0,
        "dependencies": parsed_names,
        "disallowed_found": sorted(set(found_bad)),
    }


def _us_eastern_offset(utc_dt: dt.datetime) -> dt.timedelta:
    """Pure-stdlib America/New_York offset (EST -5 / EDT -4) without requiring tzdata (ID 614)."""
    year = utc_dt.year
    # Second Sunday in March at 07:00 UTC (02:00 EST)
    mar1 = dt.datetime(year, 3, 1, tzinfo=dt.timezone.utc)
    dst_start = mar1 + dt.timedelta(days=(6 - mar1.weekday()) % 7 + 7, hours=7)
    # First Sunday in November at 06:00 UTC (02:00 EDT)
    nov1 = dt.datetime(year, 11, 1, tzinfo=dt.timezone.utc)
    dst_end = nov1 + dt.timedelta(days=(6 - nov1.weekday()) % 7, hours=6)
    return dt.timedelta(hours=-4 if dst_start <= utc_dt < dst_end else -5)


def normalize_utc_z_timestamp(value: str | dt.datetime) -> str:
    """Enforce ISO-8601 UTC Z format for all SQLite context_bus.db timestamps (ID 614)."""
    if isinstance(value, dt.datetime):
        parsed = value
    else:
        raw = str(value).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        parsed = dt.datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_eastern_display(utc_z: str) -> str:
    """Convert stored UTC Z timestamp to America/New_York display string (ID 614)."""
    norm = normalize_utc_z_timestamp(utc_z)
    utc_dt = dt.datetime.fromisoformat(norm.replace("Z", "+00:00"))
    offset = _us_eastern_offset(utc_dt)
    label = "EDT" if offset == dt.timedelta(hours=-4) else "EST"
    local_dt = utc_dt + offset
    return local_dt.strftime(f"%Y-%m-%d %H:%M:%S {label}")


def route_summary_with_gaming_failover(
    *,
    local_qwen_online: bool,
    gaming_paused: bool,
    openrouter_calls_today: int,
    openrouter_hard_cap: int = 50,
    local_fn: Callable[[], str],
    openrouter_fn: Callable[[], str],
) -> dict[str, Any]:
    """Fail over eligible summary from local Qwen4 :8080 to OpenRouter free tier within quota (ID 615)."""
    if local_qwen_online and not gaming_paused:
        return {"provider": "local_qwen4", "output": local_fn(), "failover": False}
    if int(openrouter_calls_today) >= int(openrouter_hard_cap):
        return {"provider": "deferred_quota", "output": "", "failover": True, "quota_blocked": True}
    return {"provider": "openrouter_free", "output": openrouter_fn(), "failover": True, "quota_blocked": False}


class AsyncSqliteWriteLock:
    """Serialize concurrent async SQLite writers inside Sub0 to avoid SQLITE_BUSY (ID 616)."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.write_count = 0

    async def run(self, fn: Callable[[], Any]) -> Any:
        async with self._lock:
            self.write_count += 1
            return fn()


def validate_idempotency_key(key: str | None) -> str:
    """Validate X-Idempotency-Key strictly as canonical UUID string (ID 617)."""
    clean = str(key or "").strip()
    if not clean:
        raise ValueError("Missing X-Idempotency-Key header")
    try:
        parsed = uuid.UUID(clean)
    except ValueError as exc:
        raise ValueError("Invalid X-Idempotency-Key: must be a UUID") from exc
    return str(parsed)


class IdempotencyKeyCache:
    """60s TTL cache for completed POST responses keyed by validated UUID (ID 617)."""

    def __init__(
        self,
        *,
        ttl_sec: float = IDEMPOTENCY_TTL_SEC,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_sec = max(1.0, float(ttl_sec))
        self._now = now_fn
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def lookup(self, key: str) -> dict[str, Any] | None:
        norm = validate_idempotency_key(key)
        entry = self._cache.get(norm)
        if entry is None:
            return None
        stored_at, payload = entry
        if (float(self._now()) - stored_at) >= self.ttl_sec:
            self._cache.pop(norm, None)
            return None
        return dict(payload)

    def store(self, key: str, response_payload: Mapping[str, Any]) -> str:
        norm = validate_idempotency_key(key)
        self._cache[norm] = (float(self._now()), dict(response_payload))
        return norm
