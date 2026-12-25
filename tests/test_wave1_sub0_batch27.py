"""Tests for Wave 1 Batch 27 Sub0 ops (IDs 996, 1022, 1046)."""

from __future__ import annotations

import pathlib

from sub0.wave1_batch27_ops import (
    check_overnight_status_permissions,
    summarize_24h_gpu_peaks,
    telemetry_loop_plan,
)


def test_loop_permissions_peaks_996_1022_1046(tmp_path: pathlib.Path) -> None:
    plan = telemetry_loop_plan()
    assert plan["single_event_loop"] is True and plan["spawns_subprocesses"] is False
    st_file = tmp_path / "OVERNIGHT_STATUS.json"
    st_file.write_text('{"status":"ok"}', encoding="utf-8")
    assert check_overnight_status_permissions(st_file)["exists"] is True
    peaks = summarize_24h_gpu_peaks([
        {"vram_used_gb": 16.2, "hotspot_c": 68.5},
        {"vram_used_gb": 20.4, "hotspot_c": 79.1},
    ])
    assert peaks == {"peak_vram_gb_24h": 20.4, "peak_hotspot_c_24h": 79.1}
