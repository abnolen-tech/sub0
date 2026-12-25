"""Tests for Wave 1 Batch 17 Sub0 ops (IDs 685, 686, 687, 708, 709)."""

from __future__ import annotations

import pathlib

from sub0.wave1_batch17_ops import (
    EUFY_REMINDER_COOLDOWN_SEC,
    EufyLowBatteryReminder,
    correct_arctic_lf3_pump_rpm,
    load_dad_help_payload,
    summarize_device_counts,
)


def test_device_counts_summary_685() -> None:
    devs = [{"online": True}] * 35 + [{"online": False}] * 2
    res = summarize_device_counts(devs)
    assert res["devices_online"] == 35
    assert res["devices_total"] == 37
    assert res["summary"] == "35/37"


def test_arctic_lf3_pump_rpm_686() -> None:
    res = correct_arctic_lf3_pump_rpm(1400)
    assert res["raw_rpm"] == 1400
    assert res["corrected_rpm"] == 2800
    assert correct_arctic_lf3_pump_rpm(None)["corrected_rpm"] is None


def test_readme_documents_openrouter_quota_math_687() -> None:
    readme = pathlib.Path(__file__).resolve().parents[1] / "README.md"
    text = readme.read_text(encoding="utf-8")
    assert "20 RPM" in text
    assert "50 RPD" in text


def test_dad_help_json_payload_708() -> None:
    data = load_dad_help_payload()
    assert data["schema_version"] == "dad_help.v1"
    assert len(data["steps"]) >= 3


def test_eufy_low_battery_weekly_reminder_709() -> None:
    rem = EufyLowBatteryReminder()
    first = rem.check("SoloCam S340", 18, 1000.0)
    assert first["notify"] is True
    dup = rem.check("SoloCam S340", 17, 2000.0)
    assert dup["notify"] is False
    assert dup["reason"] == "cooldown"
    next_week = rem.check("SoloCam S340", 16, 1000.0 + EUFY_REMINDER_COOLDOWN_SEC + 1.0)
    assert next_week["notify"] is True
