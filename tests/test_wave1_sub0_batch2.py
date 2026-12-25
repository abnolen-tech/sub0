"""Wave 1 Batch 2 tests for CI workflow (ID 167) and S21 battery cap (ID 168)."""

from __future__ import annotations

from pathlib import Path

from sub0.s21_battery_cap import evaluate_s21_battery_cap

ROOT = Path(__file__).resolve().parents[1]


def test_0167_ci_workflow_runs_pytest_ruff_mypy_and_coverage_gate():
    wf = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pytest" in wf
    assert "ruff check" in wf
    assert "mypy --strict" in wf
    assert "check_safety_coverage.py" in wf


def test_0168_s21_battery_cap_hysteresis_and_thermal_cutoff():
    low = evaluate_s21_battery_cap(28)
    assert low["action"] == "turn_on"
    assert low["ha_webhook_payload"]["action"] == "turn_on"

    mid = evaluate_s21_battery_cap(55)
    assert mid["action"] == "hold"
    assert mid["ha_webhook_payload"] is None

    high = evaluate_s21_battery_cap(80)
    assert high["action"] == "turn_off"
    assert high["ha_webhook_payload"]["action"] == "turn_off"

    hot = evaluate_s21_battery_cap(45, temperature_c=46.0)
    assert hot["action"] == "turn_off"
    assert hot["reason"] == "thermal_cutoff_45c"

    assert evaluate_s21_battery_cap(True)["action"] == "ignore"
    assert evaluate_s21_battery_cap(105)["action"] == "ignore"
