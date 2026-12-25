"""Tests for Wave 1 Batch 21 Sub0 ops (IDs 797-799)."""

from __future__ import annotations

from sub0.wave1_batch21_ops import (
    decode_sensor_text_safe,
    format_dual_overnight_timestamp,
    sanitize_lhm_sensor_record,
    should_emit_access_log,
)


def test_dual_utc_eastern_797() -> None:
    dual = format_dual_overnight_timestamp("2026-12-25T10:30:00Z")
    assert dual["utc"] == "2026-12-25T10:30:00Z"
    assert dual["eastern"].endswith("EST")


def test_suppress_overnight_200_access_log_798() -> None:
    assert should_emit_access_log("GET", "/overnight", 200) is False
    assert should_emit_access_log("GET", "/overnight?v=1", 200) is False
    assert should_emit_access_log("GET", "/overnight", 500) is True
    assert should_emit_access_log("POST", "/govee/room/den/off", 200) is True


def test_non_utf8_sensor_decode_799() -> None:
    cleaned = decode_sensor_text_safe(b"GPU Temp \xb0C")
    assert "GPU Temp" in cleaned
    rec = sanitize_lhm_sensor_record({"name": b"CPU \xff Tdie", "value": 58.2})
    assert "CPU" in rec["name"]
    assert rec["value"] == 58.2
