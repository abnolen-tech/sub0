"""Tests for Wave 1 Batch 22 Sub0 ops (IDs 832-834)."""

from __future__ import annotations

import json
import sqlite3

from sub0.wave1_batch22_ops import (
    KIOSK_SUMMARY_MAX_BYTES,
    build_kiosk_summary,
    check_openrouter_free_models_freshness,
    init_context_bus_composite_indexes,
)


def test_kiosk_summary_under_4kb_832() -> None:
    s = build_kiosk_summary(
        local_time="05:45 EST",
        weather_short="48 F Dry",
        locks_summary="All Locked",
        pc1_temp_c=58.2,
        ups_pct=100,
        alert_count=0,
    )
    assert s["locks_read_only"] is True
    assert len(json.dumps(s, separators=(",", ":")).encode("utf-8")) <= KIOSK_SUMMARY_MAX_BYTES


def test_openrouter_model_freshness_833() -> None:
    res = check_openrouter_free_models_freshness(
        ["openrouter/free", "legacy/gone:free"],
        [{"id": "openrouter/free"}],
    )
    assert res["ok"] is False
    assert res["deprecated_or_missing"] == ["legacy/gone:free"]


def test_composite_indexes_834() -> None:
    conn = sqlite3.connect(":memory:")
    idxs = init_context_bus_composite_indexes(conn)
    assert "idx_events_source_created" in idxs
    assert "idx_telemetry_host_ts" in idxs
    conn.close()
