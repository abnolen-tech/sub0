"""Tests for Wave 1 Batch 26 Sub0 ops (IDs 992, 995)."""

from __future__ import annotations

from sub0.wave1_batch26_ops import (
    classify_telemetry_retention,
    rollup_bucket_min_avg_max,
    should_reload_qwen4_after_gaming,
)


def test_qwen4_reload_and_retention_rollup_992_995() -> None:
    assert should_reload_qwen4_after_gaming(game_running=True, idle_since_exit_sec=999.0)["reload"] is False
    assert should_reload_qwen4_after_gaming(game_running=False, idle_since_exit_sec=599.0)["reload"] is False
    assert should_reload_qwen4_after_gaming(game_running=False, idle_since_exit_sec=600.0)["reload"] is True
    assert classify_telemetry_retention(3.0) == "raw_5s"
    assert classify_telemetry_retention(30.0) == "downsample_5m"
    assert classify_telemetry_retention(91.0) == "purge"
    assert rollup_bucket_min_avg_max([50.0, 60.0, 70.0]) == {"min": 50.0, "avg": 60.0, "max": 70.0}
