"""Wave 1 Batch 5 Sub0 ops, backup freshness, FTS5 safety, version checks & circuit breaker.

Pure Python 3 stdlib only. Zero live firewall/EventLog/HTTP calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 312, 313, 316, 318, 319, 321, 322, 323, 353.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from typing import Any, Callable

# 0321: FTS5 reserved keywords & syntax characters to neutralize.
_FTS5_SPECIAL_CHARS_RE = re.compile(r'["\'*^():{}~+\-\\/;]+')
_FTS5_RESERVED_OPS: frozenset[str] = frozenset({"AND", "OR", "NOT", "NEAR"})

# 0322: Pinned minimum security version baselines.
MIN_HA_CORE_VERSION: tuple[int, ...] = (2026, 12, 2)
MIN_TAILSCALE_VERSION: tuple[int, ...] = (1, 106, 5)


def check_haos_backup_freshness(
    backups: list[dict[str, Any]] | None,
    *,
    max_age_days: float = 7.0,
) -> dict[str, Any]:
    """Verify at least one encrypted HAOS backup is newer than max_age_days (ID 312)."""
    fresh_encrypted: list[str] = []
    for bk in backups or []:
        if not isinstance(bk, dict):
            continue
        encrypted = bk.get("protected") is True or bk.get("encrypted") is True
        age_days = bk.get("age_days")
        if (
            encrypted
            and not isinstance(age_days, bool)
            and isinstance(age_days, (int, float))
            and 0.0 <= float(age_days) < float(max_age_days)
        ):
            fresh_encrypted.append(str(bk.get("slug") or bk.get("name") or "backup"))
    return {
        "ok": len(fresh_encrypted) > 0,
        "fresh_encrypted_count": len(fresh_encrypted),
        "max_age_days": float(max_age_days),
        "matches": fresh_encrypted,
    }


def detect_unexpected_reboot_event41(events: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Detect Windows Event ID 41 (Kernel-Power) records for Touch0 alert (ID 313)."""
    hits = [
        ev
        for ev in (events or [])
        if isinstance(ev, dict) and int(ev.get("event_id", -1)) == 41
    ]
    return {
        "detected": len(hits) > 0,
        "count": len(hits),
        "alert_priority": "P1" if hits else "Info",
        "message": (
            f"Unexpected PC 1 reboot detected ({len(hits)} Kernel-Power Event 41)."
            if hits
            else "No unexpected Kernel-Power reboots."
        ),
    }


def verify_firewall_rule_record(
    rule_names: list[str] | None,
    *,
    expected_rule: str = "CommandCenter-8788-LAN-Tailscale",
) -> dict[str, Any]:
    """Read-only check confirming expected firewall rule name is present (ID 316)."""
    present = any(str(r or "").strip() == expected_rule for r in (rule_names or []))
    return {
        "ok": present,
        "expected_rule": expected_rule,
        "warning": "" if present else f"Firewall rule '{expected_rule}' missing.",
    }


def ingest_nws_storm_webhook(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize HA NWS severe weather webhook payload for fast Storm Mode fanout (ID 318)."""
    if not isinstance(payload, dict):
        return {"accepted": False, "storm_mode": False, "reason": "invalid_payload"}
    event = str(payload.get("event") or "").strip()
    area = str(payload.get("area") or "Five Forks").strip()
    sev_raw = str(payload.get("severity") or "").strip().lower()
    if not event:
        return {"accepted": False, "storm_mode": False, "reason": "missing_event"}
    is_severe = any(tok in event.lower() for tok in ("tornado", "severe thunderstorm", "flash flood", "high wind")) or sev_raw in {"extreme", "severe"}
    return {
        "accepted": True,
        "event": event[:80],
        "area": area[:64],
        "storm_mode": is_severe,
        "priority": "P0" if "tornado" in event.lower() else ("P1" if is_severe else "Info"),
    }


def plan_govee_room_batch_off(
    room: str,
    devices: list[dict[str, Any]],
    *,
    protected_ids: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Plan /govee/room/{name}/off batch strictly excluding protected PC plugs (ID 319)."""
    target_room = str(room or "").strip().lower()
    off_ids: list[str] = []
    excluded_ids: list[str] = []
    for dev in devices or []:
        if not isinstance(dev, dict):
            continue
        dev_room = str(dev.get("room") or "").strip().lower()
        if target_room and dev_room != target_room:
            continue
        dev_id = str(dev.get("id") or "").strip()
        name_l = str(dev.get("name") or dev_id).strip().lower()
        if dev_id in protected_ids or dev.get("is_pc_plug") is True or "pc smart plug" in name_l:
            excluded_ids.append(dev_id)
        elif dev_id:
            off_ids.append(dev_id)
    assert set(off_ids).isdisjoint(set(excluded_ids))
    return {"room": target_room, "turn_off_ids": off_ids, "excluded_ids": excluded_ids}


def sanitize_fts5_query(raw_query: str | None, *, max_terms: int = 8) -> str:
    """Neutralize FTS5 operators (NEAR, NOT, AND, OR, quotes) to prevent 500 errors (ID 321)."""
    text = str(raw_query or "").strip()
    if not text:
        return ""
    cleaned = _FTS5_SPECIAL_CHARS_RE.sub(" ", text)
    tokens: list[str] = []
    for tok in cleaned.split():
        if tok.upper() in _FTS5_RESERVED_OPS:
            continue
        safe_tok = re.sub(r"[^A-Za-z0-9_]", "", tok)
        if safe_tok:
            tokens.append(f'"{safe_tok}"')
        if len(tokens) >= max(1, int(max_terms)):
            break
    return " ".join(tokens)


def _parse_version_tuple(raw: str | None) -> tuple[int, ...] | None:
    if not raw:
        return None
    nums = re.findall(r"\d+", str(raw))
    if not nums:
        return None
    return tuple(int(n) for n in nums[:3])


def check_version_baseline(
    *,
    ha_version: str | None,
    tailscale_version: str | None,
    min_ha: tuple[int, ...] = MIN_HA_CORE_VERSION,
    min_tailscale: tuple[int, ...] = MIN_TAILSCALE_VERSION,
) -> dict[str, Any]:
    """Compare running HA Core and Tailscale versions against pinned baselines (ID 322)."""
    ha_t = _parse_version_tuple(ha_version)
    ts_t = _parse_version_tuple(tailscale_version)
    ha_ok = ha_t is not None and ha_t >= min_ha
    ts_ok = ts_t is not None and ts_t >= min_tailscale
    return {
        "ok": ha_ok and ts_ok,
        "ha_core": {"version": ha_version, "meets_baseline": ha_ok, "min": ".".join(map(str, min_ha))},
        "tailscale": {"version": tailscale_version, "meets_baseline": ts_ok, "min": ".".join(map(str, min_tailscale))},
    }


def dry_run_sqlite_restore_verify(backup_path: str) -> dict[str, Any]:
    """Restore SQLite backup to :memory: and verify PRAGMA integrity_check (ID 323)."""
    src = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
    mem = sqlite3.connect(":memory:")
    try:
        src.backup(mem)
        row = mem.execute("PRAGMA integrity_check;").fetchone()
        verdict = str(row[0]) if row else "unknown"
        return {"ok": verdict.lower() == "ok", "integrity_check": verdict}
    finally:
        mem.close()
        src.close()


class UpstreamCircuitBreaker:
    """30-second circuit breaker returning cached state when HAOS/upstream reboots (ID 353)."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        open_sec: float = 30.0,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.open_sec = max(1.0, float(open_sec))
        self._now = now_fn
        self._lock = threading.Lock()
        self._failures = 0
        self._open_until: float = 0.0
        self._last_good: Any = None

    def call(self, fetch_fn: Callable[[], Any]) -> tuple[Any, str]:
        now = float(self._now())
        with self._lock:
            if now < self._open_until:
                return self._last_good, "circuit_open_cached"
        try:
            value = fetch_fn()
        except Exception:
            with self._lock:
                self._failures += 1
                if self._failures >= self.failure_threshold:
                    self._open_until = float(self._now()) + self.open_sec
                return self._last_good, "fallback_cached"
        with self._lock:
            self._failures = 0
            self._open_until = 0.0
            self._last_good = value
        return value, "live"
