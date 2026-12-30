"""Tests for zero-cost-orchestrator --zero-suite-doctor CLI."""

from __future__ import annotations

import json

from sub0.cli import main


def test_zero_suite_doctor_json_passes(capsys) -> None:
    rc = main(["--zero-suite-doctor", "--json"])
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert rc == 0
    assert payload["schema"] == "zero_suite_doctor_v1"
    assert payload["ok"] is True
    assert payload["spend_usd"] == 0.0
    assert payload["checks"]["admin_mode_default_off"] is True
    assert payload["checks"]["catastrophic_locks_enforced_403"] is True
    assert payload["checks"]["vehicle0_dry_run_and_sc_cap"] is True
