"""Wave 1 Batch 18 Sub0 Dad phrasing, redacted config, VRAM trend, HTTP errors & kiosk curve.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 710, 711, 712, 713, 714, 715, 716, 717.
"""

from __future__ import annotations

import contextlib
import json
import pathlib
import sqlite3
from typing import Any, Callable, Iterable, Mapping

# ID 710: Technical code -> plain-English Dad phrasing.
DAD_STATUS_PHRASES: dict[str, str] = {
    "LHM_OK": "All Systems Normal",
    "HA_WS_CONNECTED": "Home Hub Connected",
    "HA_UPDATING": "Home Hub Updating",
    "WAN_CHECK": "Checking Internet",
    "GOVEE_LAN_OK": "Lights Fast Local Mode",
    "GOVEE_CLOUD_FALLBACK": "Lights Backup Mode",
    "UPS_ON_BATTERY": "Running on Backup Battery",
    "GAMING_PAUSED": "Quiet Mode for Gaming",
}

# ID 711: Safe non-secret key prefixes/names exposed by /config/redacted.
SAFE_CONFIG_KEYS: frozenset[str] = frozenset({
    "port",
    "bind_host",
    "ttl_sec",
    "feature_flags",
    "protected_plug_ids",
    "openrouter_daily_cap",
    "adrenalin_pin",
})

# ID 713: Structured error copy for HTTP 400 / 403 / 409.
_ERROR_COPY: dict[int, tuple[str, str, str]] = {
    400: ("BAD_REQUEST", "That request was formatted incorrectly.", "Refresh the screen and try again."),
    403: ("FORBIDDEN", "This action is blocked for safety.", "Check your token or unlock biometric access."),
    409: ("CONFLICT", "Action conflicts with the current device state.", "Wait for the current action to finish and retry."),
}


def translate_status_for_dad(code: str) -> str:
    """Translate technical status code to plain English for Kiosk & /dad-help (ID 710)."""
    key = str(code or "").strip().upper()
    return DAD_STATUS_PHRASES.get(key, "Status Checked")


def build_redacted_config_view(raw_config: Mapping[str, Any]) -> dict[str, Any]:
    """Return safe non-secret runtime flags for /config/redacted (ID 711)."""
    out: dict[str, Any] = {}
    for k, v in raw_config.items():
        lk = str(k).strip().lower()
        if any(bad in lk for bad in ("secret", "token", "key", "password", "auth", "cookie", "env")):
            continue
        if lk in SAFE_CONFIG_KEYS:
            out[lk] = v
    return out


def analyze_vram_fragmentation_trend(samples: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Detect slow Vulkan VRAM allocator growth over 7-day hourly samples (ID 712)."""
    pts = [
        float(s["used_gb"]) / max(0.1, float(s["total_gb"])) * 100.0
        for s in samples
        if isinstance(s.get("used_gb"), (int, float)) and isinstance(s.get("total_gb"), (int, float))
    ]
    if len(pts) < 2:
        return {"sample_count": len(pts), "growth_pct_pts": 0.0, "leak_alert": False}
    growth = round(pts[-1] - pts[0], 2)
    return {
        "sample_count": len(pts),
        "start_pct": round(pts[0], 2),
        "end_pct": round(pts[-1], 2),
        "growth_pct_pts": growth,
        "leak_alert": growth >= 10.0,
    }


def build_human_http_error(status_code: int, *, detail: str = "") -> dict[str, Any]:
    """Return structured error_code, message, and remediation_hint for 400/403/409 (ID 713)."""
    code, msg, hint = _ERROR_COPY.get(
        int(status_code),
        ("HTTP_ERROR", f"Request failed ({int(status_code)}).", "Try again in a moment."),
    )
    payload: dict[str, Any] = {
        "status_code": int(status_code),
        "error_code": code,
        "message": msg,
        "remediation_hint": hint,
    }
    if detail:
        payload["detail"] = str(detail)[:160]
    return payload


def check_windows_pending_reboot(
    *,
    registry_probe_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Read-only Windows Update RebootRequired check (mockable offline) (ID 714)."""
    if registry_probe_fn is not None:
        pending = bool(registry_probe_fn())
    else:
        pending = False
    return {
        "pending_reboot": pending,
        "read_only": True,
        "label": "Reboot Pending" if pending else "No Reboot Pending",
    }


def evaluate_presence_freshness(
    people_ages_min: Mapping[str, float | None],
    *,
    stale_after_min: float = 30.0,
) -> dict[str, dict[str, Any]]:
    """Track HA Companion presence freshness minutes per person (ID 715)."""
    out: dict[str, dict[str, Any]] = {}
    for person, age in people_ages_min.items():
        name = str(person).strip()
        if not name:
            continue
        if age is None or isinstance(age, bool) or age < 0:
            out[name] = {"age_min": None, "stale": True}
        else:
            val = round(float(age), 1)
            out[name] = {"age_min": val, "stale": val > float(stale_after_min)}
    return out


class KioskBatteryCurveStore:
    """SQLite store for S21 Ultra kiosk 30-80% battery curve verification (ID 716)."""

    def __init__(self, db_path: str | pathlib.Path) -> None:
        self.db_path = pathlib.Path(db_path)
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kiosk_battery_samples (
                    ts_utc TEXT NOT NULL,
                    battery_pct INTEGER NOT NULL,
                    charging INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def record(self, ts_utc: str, battery_pct: int, charging: bool) -> None:
        pct = max(0, min(100, int(battery_pct)))
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "INSERT INTO kiosk_battery_samples (ts_utc, battery_pct, charging) VALUES (?, ?, ?)",
                (str(ts_utc), pct, 1 if charging else 0),
            )
            conn.commit()

    def summary(self) -> dict[str, Any]:
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT COUNT(*), MIN(battery_pct), MAX(battery_pct) FROM kiosk_battery_samples"
            ).fetchone()
        count, min_p, max_p = int(row[0]), row[1], row[2]
        in_band = count > 0 and int(min_p) >= 30 and int(max_p) <= 80
        return {
            "count": count,
            "min_pct": min_p,
            "max_pct": max_p,
            "within_30_80_band": in_band,
        }


def fast_json_dumps_bytes(payload: Mapping[str, Any]) -> bytes:
    """Compact UTF-8 JSON serializer (stdlib fast path; zero extra deps) (ID 717)."""
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
