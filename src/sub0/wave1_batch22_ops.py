"""Wave 1 Batch 22 Sub0 /kiosk/summary <4KB, OpenRouter model freshness & SQLite composite indexes.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 832, 833, 834.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable, Mapping

# ID 832: Hard byte budget for /kiosk/summary ultra-compact payload.
KIOSK_SUMMARY_MAX_BYTES: int = 4096


def build_kiosk_summary(
    *,
    local_time: str,
    weather_short: str,
    locks_summary: str,
    pc1_temp_c: float,
    ups_pct: int,
    alert_count: int,
) -> dict[str, Any]:
    """Build ultra-compact <4 KB JSON payload for S21 Ultra /kiosk/summary (ID 832)."""
    payload = {
        "schema": "kiosk_summary.v1",
        "time": str(local_time).strip()[:32],
        "weather": str(weather_short).strip()[:80],
        "locks": str(locks_summary).strip()[:64],
        "locks_read_only": True,
        "pc1_temp_c": round(float(pc1_temp_c), 1),
        "ups_pct": max(0, min(100, int(ups_pct))),
        "alerts": max(0, int(alert_count)),
    }
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if len(encoded) > KIOSK_SUMMARY_MAX_BYTES:
        raise ValueError(f"/kiosk/summary exceeded {KIOSK_SUMMARY_MAX_BYTES} bytes ({len(encoded)})")
    return payload


def check_openrouter_free_models_freshness(
    configured_ids: Iterable[str],
    live_catalog: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Verify configured :free OpenRouter slugs remain present in catalog (offline) (ID 833)."""
    available = {str(item.get("id") or "").strip() for item in live_catalog if item.get("id")}
    configured = [str(cid).strip() for cid in configured_ids if str(cid).strip()]
    missing = sorted(cid for cid in configured if cid not in available)
    return {
        "ok": len(missing) == 0,
        "checked": len(configured),
        "deprecated_or_missing": missing,
    }


def init_context_bus_composite_indexes(conn: sqlite3.Connection) -> list[str]:
    """Create composite indexes keeping 30-day queries fast (<5ms) (ID 834)."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, source TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS telemetry (id INTEGER PRIMARY KEY, host TEXT NOT NULL, ts TEXT NOT NULL, val REAL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_source_created ON events (source, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_telemetry_host_ts ON telemetry (host, ts DESC)")
    conn.commit()
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='index' ORDER BY name").fetchall()
    return [str(r[0]) for r in rows]
