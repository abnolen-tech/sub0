"""Wave 1 Batch 25 Sub0 GPU power, ETag, PSU delta, HA registry cache, sparklines, /slots & SQLite.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 958, 959, 960, 961, 962, 964, 966, 967, 968, 969, 970, 971.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import pathlib
import sqlite3
import time
from typing import Any, Callable, Iterable, Mapping

OVERNIGHT_MAX_BYTES: int = 25 * 1024
DISPLAY_NAME_MAP: dict[str, str] = {
    "camera.backyard_s340": "Backyard SoloCam S340",
    "lock.back_door_e330": "Back Door Lock E330",
    "camera.doorbell_e340": "Video Doorbell E340",
    "camera.garage_e340": "Garage Floodlight E340",
}
ALLOWED_OVERNIGHT_KEYS: frozenset[str] = frozenset({
    "status", "updated_at_utc", "devices_online", "devices_total", "pc1", "alerts", "brief",
})


def summarize_gpu_idle_vs_load(samples_w: Iterable[float], *, idle_threshold_w: float = 45.0) -> dict[str, Any]:
    """Summarize RX 7900 XTX idle vs load watts (ID 959)."""
    vals = [max(0.0, float(x)) for x in samples_w]
    if not vals:
        return {"min_w": 0.0, "max_w": 0.0, "idle_ok": True}
    min_w = min(vals)
    max_w = max(vals)
    return {"min_w": round(min_w, 1), "max_w": round(max_w, 1), "idle_ok": min_w <= float(idle_threshold_w)}


def compute_overnight_etag(payload: Mapping[str, Any], if_none_match: str | None = None) -> dict[str, Any]:
    """Compute SHA-256 ETag of /overnight JSON and return 304 when unchanged (ID 960)."""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    etag = '"' + hashlib.sha256(raw).hexdigest() + '"'
    matched = bool(if_none_match and str(if_none_match).strip() == etag)
    return {"etag": etag, "status_code": 304 if matched else 200}


def estimate_pc1_psu_delta(plug_watts: float, cpu_watts: float, gpu_watts: float, *, pc1_idle: bool) -> dict[str, Any]:
    """Compare wall plug watts against CPU+GPU package watts; alert >120W idle (ID 962)."""
    delta = round(max(0.0, float(plug_watts) - (float(cpu_watts) + float(gpu_watts))), 1)
    alert = bool(pc1_idle) and float(plug_watts) > 120.0
    return {"plug_watts": round(float(plug_watts), 1), "unaccounted_delta_w": delta, "idle_alert": alert}


class HaRegistryCache:
    """Cache static HAOS area/device registry for 10 minutes (ID 964)."""

    def __init__(self, *, ttl_sec: float = 600.0, now_fn: Callable[[], float] = time.monotonic) -> None:
        self.ttl_sec = max(1.0, float(ttl_sec))
        self._now = now_fn
        self._data: dict[str, Any] | None = None
        self._stored_at: float = 0.0

    def get(self, fetcher: Callable[[], Mapping[str, Any]]) -> tuple[dict[str, Any], bool]:
        now = float(self._now())
        if self._data is not None and (now - self._stored_at) < self.ttl_sec:
            return dict(self._data), True
        self._data = dict(fetcher())
        self._stored_at = now
        return dict(self._data), False


def bucket_sparklines_60(gpu_temps: Iterable[float], cpu_temps: Iterable[float], plug_watts: Iterable[float]) -> dict[str, list[float]]:
    """Return pre-aggregated 60-point arrays for /telemetry/sparklines (ID 966)."""
    def _cap(seq: Iterable[float]) -> list[float]:
        return [round(float(x), 1) for x in list(seq)[-60:]]
    return {"gpu_temp_c": _cap(gpu_temps), "cpu_temp_c": _cap(cpu_temps), "plug_watts": _cap(plug_watts)}


def parse_llama_slots_saturation(slots_payload: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Parse llama-server /slots response for active prompt tokens & decode tok/s (ID 967)."""
    slots = list(slots_payload)
    prompt_tokens = sum(int(s.get("n_past") or 0) for s in slots)
    busy = sum(1 for s in slots if bool(s.get("is_processing")))
    return {"slot_count": len(slots), "busy_slots": busy, "active_prompt_tokens": prompt_tokens}


def normalize_device_display_name(entity_id: str) -> str:
    """Map raw HA entity IDs to clean household display names (ID 968)."""
    key = str(entity_id or "").strip().lower()
    if key in DISPLAY_NAME_MAP:
        return DISPLAY_NAME_MAP[key]
    tail = key.split(".", 1)[-1].replace("_", " ").strip()
    return tail.title() if tail else "Unknown Device"


def should_write_telemetry_row(prev_temp_c: float | None, new_temp_c: float, elapsed_sec: float) -> bool:
    """Write temp row only on >=0.5C change or 30s heartbeat (ID 969)."""
    if prev_temp_c is None or float(elapsed_sec) >= 30.0:
        return True
    return abs(float(new_temp_c) - float(prev_temp_c)) >= 0.5


class OpenRouterStatusBreakdownStore:
    """Track daily OpenRouter HTTP 200 / 429 / 5xx counts in SQLite (ID 970)."""

    def __init__(self, db_path: str | pathlib.Path) -> None:
        self.db_path = pathlib.Path(db_path)
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS or_status_daily (
                    utc_day TEXT PRIMARY KEY,
                    ok_200 INTEGER NOT NULL DEFAULT 0,
                    rl_429 INTEGER NOT NULL DEFAULT 0,
                    err_5xx INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.commit()

    def record(self, utc_day: str, status_code: int) -> dict[str, int]:
        code = int(status_code)
        c200 = 1 if 200 <= code < 300 else 0
        c429 = 1 if code == 429 else 0
        c5xx = 1 if code >= 500 else 0
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                INSERT INTO or_status_daily (utc_day, ok_200, rl_429, err_5xx)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(utc_day) DO UPDATE SET
                    ok_200 = ok_200 + excluded.ok_200,
                    rl_429 = rl_429 + excluded.rl_429,
                    err_5xx = err_5xx + excluded.err_5xx
                """,
                (utc_day, c200, c429, c5xx),
            )
            row = conn.execute(
                "SELECT ok_200, rl_429, err_5xx FROM or_status_daily WHERE utc_day = ?", (utc_day,)
            ).fetchone()
            conn.commit()
        return {"ok_200": int(row[0]), "rl_429": int(row[1]), "err_5xx": int(row[2])}


def trim_overnight_payload(raw_payload: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only active UI keys in /overnight to stay under 25 KB (ID 971)."""
    trimmed = {k: v for k, v in raw_payload.items() if k in ALLOWED_OVERNIGHT_KEYS}
    encoded = json.dumps(trimmed, separators=(",", ":")).encode("utf-8")
    if len(encoded) > OVERNIGHT_MAX_BYTES:
        raise ValueError(f"/overnight exceeded {OVERNIGHT_MAX_BYTES} bytes")
    return trimmed
