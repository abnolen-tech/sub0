"""Tests for Wave 1 Batch 30 Sub0 ops (IDs 1147,1236-1242,1244-1246)."""

from __future__ import annotations

import asyncio
import gzip
import json
import pathlib

from sub0.wave1_batch30_ops import (
    build_sub0_version_payload,
    calc_lec_cost_summary,
    check_stale_tvs_removed,
    compress_backup_gzip,
    format_plain_status_line,
    has_legacy_non_wal_sqlite_scripts,
    redact_with_precompiled_regexes,
    ruff_style_policy,
    verify_flash_attn_in_llama_log,
    write_snapshot_async,
)


def test_batch30_sub0_ops(tmp_path: pathlib.Path) -> None:
    lec = calc_lec_cost_summary([10.0, 20.0])
    assert lec["total_kwh"] == 30.0 and lec["effective_date"] == "Dec 2026"
    assert ruff_style_policy()["isort_rule"] == "I"
    assert has_legacy_non_wal_sqlite_scripts(pathlib.Path(__file__).resolve().parents[1] / "src") == []
    assert "sec99" not in redact_with_precompiled_regexes("GET /a?token=sec99 Authorization: Bearer tok123")
    assert "tok123" not in redact_with_precompiled_regexes("Authorization: Bearer tok123")

    bak = tmp_path / "context.db.bak"
    bak.write_bytes(b"A" * 1024)
    gz = compress_backup_gzip(bak)
    assert gz.exists() and gzip.decompress(gz.read_bytes()) == b"A" * 1024

    assert verify_flash_attn_in_llama_log("flash_attn = 1") is True
    assert format_plain_status_line(healthy=True, devices_online=37, devices_total=37, alerts=0) == "OK devices=37/37 alerts=0"
    assert build_sub0_version_payload(git_sha="b5e134c", llama_build="b13267", uptime_sec=42.0)["llama_build"] == "b13267"
    assert check_stale_tvs_removed(["light.desk"])["clean"] is True
    assert check_stale_tvs_removed(["media_player.xbr-55x900e"])["clean"] is False

    out = asyncio.run(write_snapshot_async(tmp_path / "OVERNIGHT_STATUS.json", {"status": "ok"}))
    assert json.loads(out.read_text(encoding="utf-8")) == {"status": "ok"}
