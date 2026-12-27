"""Tests for Zero-Suite Full Health Snapshot CLI & module."""

from __future__ import annotations

import json
from pathlib import Path

from sub0 import cli
from sub0.health_snapshot import collect_full_health_snapshot, format_health_snapshot_table


def test_collect_full_health_snapshot_all_online(tmp_path: Path) -> None:
    apk = tmp_path / "Sub0" / "static" / "downloads" / "touch0.apk"
    apk.parent.mkdir(parents=True, exist_ok=True)
    apk.write_bytes(b"PK\x03\x04" + b"0" * 1024)

    v0 = tmp_path / "Vehicle0" / "src" / "tcost_matrix.py"
    v0.parent.mkdir(parents=True, exist_ok=True)
    v0.write_text("DRY_RUN = True\n", encoding="utf-8")

    snap = collect_full_health_snapshot(tmp_path, probe_fn=lambda _h, _p: True)
    assert snap["overall_status"] == "HEALTHY"
    assert snap["services_online"] == snap["services_total"]
    assert snap["touch0_apk"]["present"] is True
    assert snap["touch0_apk"]["within_budget"] is True
    assert snap["vehicle0_dry_run_verified"] is True
    table = format_health_snapshot_table(snap)
    assert "HEALTHY" in table
    assert "DRY_RUN=VERIFIED" in table


def test_collect_full_health_snapshot_qwen_paused(tmp_path: Path) -> None:
    (tmp_path / ".qwen4_paused").write_text("paused", encoding="utf-8")
    snap = collect_full_health_snapshot(tmp_path, probe_fn=lambda _h, port: port != 8080)
    assert snap["qwen4_paused"] is True
    assert snap["services"]["qwen4_8080"]["paused"] is True
    assert snap["overall_status"] == "HEALTHY_QWEN_PAUSED"


def test_cli_health_snapshot_json(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        cli,
        "collect_full_health_snapshot",
        lambda: {
            "schema": "zero_suite_health_snapshot_v1",
            "checked_at_utc": "2026-12-27T18:00:00+00:00",
            "overall_status": "HEALTHY",
            "services_online": 6,
            "services_total": 6,
            "qwen4_paused": False,
            "services": {},
            "touch0_apk": {"present": True, "size_mb": 4.29, "within_budget": True, "sha256": "abc"},
            "vehicle0_dry_run_verified": True,
            "spend_usd": 0.0,
        },
    )
    rc = cli.main(["--health-snapshot", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["overall_status"] == "HEALTHY"
