"""Smoke tests for scripts/zero_suite_doctor.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("zero_suite_doctor", ROOT / "scripts" / "zero_suite_doctor.py")
assert SPEC and SPEC.loader
DOCTOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DOCTOR)


def test_doctor_report_schema_and_spend_cap() -> None:
    report = DOCTOR.run_doctor(include_validators=False)
    assert "repos" in report and len(report["repos"]) == 6
    assert "ports" in report and "mobile_kiosk_gateway" in report["ports"]
    assert "qwen4_health_500ms" in report
    assert report["brand_kit_ready"] is True
    assert report["spend_cap_usd"] == 0.0
