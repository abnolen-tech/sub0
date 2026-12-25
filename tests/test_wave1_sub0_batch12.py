"""Unit tests for Wave 1 Batch 12 Sub0 resilience, TTL cache, SMART, inventory & Govee guards."""

from __future__ import annotations

import json

import pytest

from sub0.wave1_batch12_resilience import (
    build_govee_bridge_health,
    build_qwen4_json_schema_response_format,
    check_eufy_bridge_heartbeat,
    check_telemetry_deadman,
    compute_ws_backoff_sec,
    detect_govee_dreamview_group_risk,
    detect_govee_inventory_drift,
    detect_ha_entity_drift,
    execute_govee_udp_with_fallback,
    LhmTtlCache,
    normalize_nvme_smart_record,
    run_startup_retries,
    validate_overnight_status_json,
)


def test_startup_retries_and_lhm_ttl_cache_id582_id583() -> None:
    calls = {"n": 0}

    def _connect() -> bool:
        calls["n"] += 1
        return calls["n"] == 3

    assert run_startup_retries(_connect, max_attempts=3) == {"ok": True, "attempts": 3}

    now = {"t": 10.0}
    fetches = {"n": 0}
    cache = LhmTtlCache(ttl_sec=3.0, now_fn=lambda: now["t"])

    def _fetch() -> dict[str, int]:
        fetches["n"] += 1
        return {"n": fetches["n"]}

    v1, hit1 = cache.get(_fetch)
    v2, hit2 = cache.get(_fetch)
    v3, hit3 = cache.get(_fetch, bypass_cache=True)
    assert (v1, hit1) == ({"n": 1}, False)
    assert (v2, hit2) == ({"n": 1}, True)
    assert (v3, hit3) == ({"n": 2}, False)
    now["t"] = 14.0
    v4, hit4 = cache.get(_fetch)
    assert (v4, hit4) == ({"n": 3}, False)


def test_ws_backoff_smart_deadman_and_eufy_id584_to_id587_id594() -> None:
    assert compute_ws_backoff_sec(0, jitter_fn=lambda a, b: 0.0) == 2.0
    assert compute_ws_backoff_sec(10, jitter_fn=lambda a, b: 5.0) == 60.0
    rec = normalize_nvme_smart_record({"drive": "Crucial P5 Plus", "composite_temp_c": 42, "available_spare_pct": 100, "tbw": 12.5})
    assert rec["available_spare_pct"] == 100.0
    assert check_telemetry_deadman(61.0)["stale"] is True
    assert check_telemetry_deadman(30.0)["stale"] is False
    assert check_eufy_bridge_heartbeat(6 * 3600 + 1)["alert"] is True
    assert check_eufy_bridge_heartbeat(600)["healthy"] is True


def test_govee_health_groups_drift_schema_and_fallback_id588_to_id595() -> None:
    assert build_govee_bridge_health(udp_bound=True, discovered_devices=23, cloud_quota_ok=True)["healthy"] is True
    assert detect_govee_dreamview_group_risk(["dreamview_living_room"])["safe"] is False
    assert detect_ha_entity_drift(35)["drift_alert"] is True
    assert detect_ha_entity_drift(37)["drift_alert"] is False

    encoded = validate_overnight_status_json({"status": "ok", "updated_at_utc": "2026-12-25T10:00:00Z"})
    assert json.loads(encoded)["status"] == "ok"
    with pytest.raises(ValueError):
        validate_overnight_status_json({"status": "ok"})

    fmt = build_qwen4_json_schema_response_format("digest", {"type": "object"})
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["strict"] is True

    drift = detect_govee_inventory_drift([f"d{i}" for i in range(22)], [f"d{i}" for i in range(23)])
    assert drift["drift_alert"] is True
    assert drift["missing_ids"] == ["d22"]

    fb = execute_govee_udp_with_fallback(lambda: False, lambda: True)
    assert fb == {"ok": True, "path": "cloud_v2", "udp_attempts": 2}
