"""Wave 1 Batch 6 Sub0 router, UDP recovery, OpenRouter 50 RPD guard, cache & pump RPM.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 354, 356, 357, 370, 397.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

# 0354: Windows socket error codes requiring UDP socket rebind.
_UDP_REBIND_WINERRORS: frozenset[int] = frozenset({10054, 10065})


def should_rebind_udp_socket(winerror_code: int | None) -> bool:
    """Return True if Govee LAN UDP socket should rebind on WinError 10054/10065 (ID 354)."""
    if isinstance(winerror_code, bool) or not isinstance(winerror_code, int):
        return False
    return winerror_code in _UDP_REBIND_WINERRORS


def select_llm_provider(
    *,
    explicit_openrouter: bool = False,
    qwen4_healthy: bool = True,
    openrouter_quota_ok: bool = True,
) -> dict[str, Any]:
    """Route local Qwen4-35B-A3B first; touch OpenRouter only when explicitly flagged (ID 356)."""
    if explicit_openrouter and openrouter_quota_ok:
        return {"provider": "openrouter", "model_tier": "free_only", "cost_usd": 0.0, "reason": "explicit_flag"}
    if qwen4_healthy:
        return {"provider": "qwen4_local", "endpoint": "http://127.0.0.1:8080", "cost_usd": 0.0, "reason": "local_first"}
    return {"provider": "deterministic_fallback", "cost_usd": 0.0, "reason": "local_unavailable_or_quota_capped"}


class OpenRouterRpdQuotaGuard:
    """SQLite-backed 50 RPD hard local quota guard stopping at 45/50 (ID 357)."""

    def __init__(self, conn: sqlite3.Connection, *, hard_limit: int = 50, soft_cap: int = 45) -> None:
        self._conn = conn
        self.hard_limit = max(1, int(hard_limit))
        self.soft_cap = min(self.hard_limit, max(1, int(soft_cap)))
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS openrouter_rpd (day_utc TEXT PRIMARY KEY, attempts INTEGER NOT NULL);"
        )
        self._conn.commit()

    def current_attempts(self, day_utc: str) -> int:
        row = self._conn.execute("SELECT attempts FROM openrouter_rpd WHERE day_utc = ?;", (day_utc,)).fetchone()
        return int(row[0]) if row else 0

    def allow_attempt(self, day_utc: str) -> bool:
        return self.current_attempts(day_utc) < self.soft_cap

    def record_attempt(self, day_utc: str, *, http_status: int = 200) -> dict[str, Any]:
        """Count every attempt including failed HTTP 429/500 calls toward daily cap."""
        _ = http_status
        self._conn.execute(
            "INSERT INTO openrouter_rpd (day_utc, attempts) VALUES (?, 1) "
            "ON CONFLICT(day_utc) DO UPDATE SET attempts = attempts + 1;",
            (day_utc,),
        )
        self._conn.commit()
        count = self.current_attempts(day_utc)
        return {
            "day_utc": day_utc,
            "attempts": count,
            "soft_cap": self.soft_cap,
            "fallback_to_qwen4": count >= self.soft_cap,
        }


class PreSerializedOvernightCache:
    """Pre-serializes /overnight JSON bytes once per telemetry tick (ID 370)."""

    def __init__(self) -> None:
        self._payload_bytes: bytes = b"{}"
        self._tick: int = 0

    def publish(self, snapshot: dict[str, Any]) -> bytes:
        encoded = json.dumps(snapshot, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self._payload_bytes = encoded
        self._tick += 1
        return encoded

    def get_bytes(self) -> tuple[bytes, int]:
        return self._payload_bytes, self._tick


def normalize_arctic_lf3_pump_rpm(raw_rpm: int | float | None) -> dict[str, Any]:
    """Double ARCTIC Liquid Freezer III 420 raw pump RPM and flag 0 RPM failure (ID 397)."""
    if isinstance(raw_rpm, bool) or not isinstance(raw_rpm, (int, float)):
        return {"effective_rpm": None, "pump_failure_alert": False, "status": "unknown"}
    raw_val = float(raw_rpm)
    if raw_val < 0:
        return {"effective_rpm": None, "pump_failure_alert": False, "status": "invalid"}
    effective = int(round(raw_val * 2.0))
    failed = effective == 0
    return {
        "raw_rpm": int(round(raw_val)),
        "effective_rpm": effective,
        "pump_failure_alert": failed,
        "priority": "P0" if failed else "Info",
        "status": "failure" if failed else "ok",
    }
