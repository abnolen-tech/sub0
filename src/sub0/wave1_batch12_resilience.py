"""Wave 1 Batch 12 Sub0 resilience, TTL cache, backoff, SMART, inventory & Govee guards.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 582, 583, 584, 585, 586, 587, 588, 589, 590, 591, 592, 593, 594, 595.
"""

from __future__ import annotations

import json
import random
import time
from typing import Any, Callable, Iterable, Mapping

# ID 590: Baseline expected HA smart-home entity count.
BASELINE_ENTITY_COUNT: int = 37
# ID 593: Expected Govee LAN device inventory count.
EXPECTED_GOVEE_LAN_COUNT: int = 23
# ID 587: HomeBase 3 S380 heartbeat stale window (6 hours).
EUFY_HEARTBEAT_MAX_AGE_SEC: float = 6.0 * 3600.0
# ID 586: telemetry_daemon stale window (60 seconds).
TELEMETRY_STALE_MAX_AGE_SEC: float = 60.0
# ID 595: Two retry delays for Govee LAN UDP commands.
GOVEE_UDP_RETRY_DELAYS_SEC: tuple[float, float] = (0.15, 0.40)


def run_startup_retries(
    connect_fn: Callable[[], bool],
    *,
    max_attempts: int = 3,
    sleep_fn: Callable[[float], None] | None = None,
    delay_sec: float = 1.0,
) -> dict[str, Any]:
    """Retry govee_bridge startup cleanly up to 3 times while DHCP settles (ID 582)."""
    attempts = 0
    for idx in range(max(1, int(max_attempts))):
        attempts = idx + 1
        if connect_fn():
            return {"ok": True, "attempts": attempts}
        if sleep_fn is not None and idx < max_attempts - 1:
            sleep_fn(delay_sec)
    return {"ok": False, "attempts": attempts}


class LhmTtlCache:
    """3-second in-memory TTL cache for LHM :8085 with safety bypass flag (ID 583)."""

    def __init__(self, *, ttl_sec: float = 3.0, now_fn: Callable[[], float] = time.monotonic) -> None:
        self.ttl_sec = max(0.1, float(ttl_sec))
        self._now = now_fn
        self._cached: dict[str, Any] | None = None
        self._stored_at: float = 0.0

    def get(self, fetcher: Callable[[], dict[str, Any]], *, bypass_cache: bool = False) -> tuple[dict[str, Any], bool]:
        """Return (payload, from_cache). Always bypass cache for shutdown/plug-guard checks."""
        now = float(self._now())
        if not bypass_cache and self._cached is not None and (now - self._stored_at) < self.ttl_sec:
            return dict(self._cached), True
        fresh = dict(fetcher())
        self._cached = fresh
        self._stored_at = now
        return dict(fresh), False


def compute_ws_backoff_sec(
    attempt: int,
    *,
    base_sec: float = 2.0,
    cap_sec: float = 60.0,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> float:
    """Compute 2s..60s capped exponential backoff with jitter for HA WS/token reconnects (IDs 584, 594)."""
    exp = min(float(cap_sec), float(base_sec) * (2 ** max(0, int(attempt))))
    jitter = jitter_fn(0.0, exp * 0.2)
    return round(min(float(cap_sec), exp + max(0.0, jitter)), 3)


def normalize_nvme_smart_record(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize Crucial P5 Plus & 990 EVO Plus SMART snapshot for hourly storage (ID 585)."""
    return {
        "drive": str(raw.get("drive") or "unknown").strip()[:64],
        "composite_temp_c": float(raw["composite_temp_c"]) if isinstance(raw.get("composite_temp_c"), (int, float)) else None,
        "available_spare_pct": float(raw["available_spare_pct"]) if isinstance(raw.get("available_spare_pct"), (int, float)) else None,
        "tbw": float(raw["tbw"]) if isinstance(raw.get("tbw"), (int, float)) else None,
    }


def check_telemetry_deadman(heartbeat_age_sec: float | None, *, max_age_sec: float = TELEMETRY_STALE_MAX_AGE_SEC) -> dict[str, Any]:
    """Mark /overnight telemetry stale=true if heartbeat age exceeds 60s (ID 586)."""
    if heartbeat_age_sec is None or isinstance(heartbeat_age_sec, bool) or heartbeat_age_sec < 0:
        return {"stale": True, "alert": True, "reason": "heartbeat_missing"}
    stale = float(heartbeat_age_sec) > float(max_age_sec)
    return {"stale": stale, "alert": stale, "age_sec": round(float(heartbeat_age_sec), 1)}


def check_eufy_bridge_heartbeat(age_sec: float | None, *, max_age_sec: float = EUFY_HEARTBEAT_MAX_AGE_SEC) -> dict[str, Any]:
    """Alert if HomeBase 3 S380 bridge has zero updates for >6 hours (ID 587)."""
    if age_sec is None or isinstance(age_sec, bool) or age_sec < 0:
        return {"healthy": False, "alert": True, "reason": "no_eufy_heartbeat"}
    stale = float(age_sec) > float(max_age_sec)
    return {"healthy": not stale, "alert": stale, "age_sec": round(float(age_sec), 1)}


def build_govee_bridge_health(
    *,
    udp_bound: bool,
    discovered_devices: int,
    cloud_quota_ok: bool,
) -> dict[str, Any]:
    """Payload for Govee Bridge self-test GET /health on 127.0.0.1:8765 (ID 588)."""
    healthy = bool(udp_bound and discovered_devices > 0 and cloud_quota_ok)
    return {
        "bind": "127.0.0.1:8765",
        "healthy": healthy,
        "udp_bound": bool(udp_bound),
        "discovered_devices": int(discovered_devices),
        "cloud_quota_ok": bool(cloud_quota_ok),
    }


def detect_govee_dreamview_group_risk(
    group_ids: Iterable[str],
    *,
    known_crash_groups: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Warn if any Govee DreamView/group ID risks triggering govee2mqtt null-msg crash (ID 589)."""
    risky = sorted(
        str(gid).strip()
        for gid in group_ids
        if str(gid).strip() and (
            str(gid).strip() in known_crash_groups or "dreamview" in str(gid).lower()
        )
    )
    return {"safe": len(risky) == 0, "risky_group_ids": risky}


def detect_ha_entity_drift(active_count: int, *, baseline: int = BASELINE_ENTITY_COUNT) -> dict[str, Any]:
    """Alert if active HA smart-home entities drop below 37 baseline (ID 590)."""
    cur = max(0, int(active_count))
    drop = max(0, int(baseline) - cur)
    return {"active_count": cur, "baseline": int(baseline), "missing_count": drop, "drift_alert": drop > 0}


def validate_overnight_status_json(payload: Mapping[str, Any]) -> str:
    """Validate OVERNIGHT_STATUS shape before atomic write (ID 591)."""
    required = ("status", "updated_at_utc")
    for key in required:
        if key not in payload or not isinstance(payload[key], str) or not payload[key].strip():
            raise ValueError(f"OVERNIGHT_STATUS missing required string field '{key}'")
    return json.dumps(dict(payload), separators=(",", ":"), sort_keys=True)


def build_qwen4_json_schema_response_format(schema_name: str, json_schema: Mapping[str, Any]) -> dict[str, Any]:
    """Build llama-server response_format enforcing strict JSON grammar (ID 592)."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": str(schema_name).strip() or "digest_output",
            "strict": True,
            "schema": dict(json_schema),
        },
    }


def detect_govee_inventory_drift(
    discovered_ids: Iterable[str],
    expected_ids: Iterable[str],
    *,
    expected_count: int = EXPECTED_GOVEE_LAN_COUNT,
) -> dict[str, Any]:
    """Compare discovered Govee LAN devices against expected 23-device inventory (ID 593)."""
    disc = {str(x).strip() for x in discovered_ids if str(x).strip()}
    exp = {str(x).strip() for x in expected_ids if str(x).strip()}
    missing = sorted(exp - disc)
    extra = sorted(disc - exp)
    return {
        "discovered_count": len(disc),
        "expected_count": int(expected_count),
        "missing_ids": missing,
        "extra_ids": extra,
        "drift_alert": bool(missing) or len(disc) < int(expected_count),
    }


def execute_govee_udp_with_fallback(
    udp_send_fn: Callable[[], bool],
    cloud_fallback_fn: Callable[[], bool],
    *,
    sleep_fn: Callable[[float], None] | None = None,
    jitter_sec: float = 0.02,
) -> dict[str, Any]:
    """Retry unacked Govee LAN UDP twice (150ms, 400ms) before Cloud API v2 fallback (ID 595)."""
    udp_attempts = 0
    for idx, base_delay in enumerate(GOVEE_UDP_RETRY_DELAYS_SEC):
        udp_attempts = idx + 1
        if udp_send_fn():
            return {"ok": True, "path": "lan_udp", "udp_attempts": udp_attempts}
        if sleep_fn is not None:
            sleep_fn(round(base_delay + random.uniform(0.0, jitter_sec), 3))
    cloud_ok = bool(cloud_fallback_fn())
    return {"ok": cloud_ok, "path": "cloud_v2", "udp_attempts": udp_attempts}
