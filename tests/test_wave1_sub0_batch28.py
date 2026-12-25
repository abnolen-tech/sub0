"""Tests for Wave 1 Batch 28 Sub0 ops (IDs 1090-1094)."""

from __future__ import annotations

import pathlib

from sub0.wave1_batch28_ops import (
    BoundedAlertDedupSet,
    ensure_runtime_directories,
    purge_expired_buckets,
    recommended_event_loop_policy,
    safe_project_monthly_bill,
)


def test_batch28_sub0_ops_1090_to_1094(tmp_path: pathlib.Path) -> None:
    dirs = ensure_runtime_directories(tmp_path)
    assert dirs == ["logs", "backups", "data"]
    assert all((tmp_path / d).is_dir() for d in dirs)

    buckets = {"a": 10.0, "b": 200.0}
    assert purge_expired_buckets(buckets, 50.0) == 1
    assert "b" in buckets

    dedup = BoundedAlertDedupSet(max_keys=1000)
    for i in range(1050):
        assert dedup.add_if_new(f"k-{i}") is True
    assert len(dedup) == 1000
    assert dedup.add_if_new("k-1049") is False

    assert safe_project_monthly_bill(mtd_kwh=0.0, days_elapsed=0.0) == 0.0
    assert safe_project_monthly_bill(mtd_kwh=100.0, days_elapsed=10.0, rate_per_kwh=0.156) == 46.8
    assert recommended_event_loop_policy()["requires_native_ext"] is False
