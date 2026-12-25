"""Tests for Wave 1 Batch 23 Sub0 ops (IDs 835,837-839,861,877,895)."""

from __future__ import annotations

import asyncio
import pathlib

from sub0.wave1_batch23_ops import (
    TelemetryInsertBatcher,
    check_env_file_metadata_warning,
    check_lec_monthly_bill_anomaly,
    gather_poll_tasks,
    poll_cadence_plan,
    shared_httpx_pool_policy,
    verify_backup_sha256_sidecar,
    write_backup_sha256_sidecar,
)


def test_telemetry_batcher_and_cadence_835_837() -> None:
    b = TelemetryInsertBatcher(batch_size=3)
    assert b.add({"t": 1}) is None
    assert b.add({"t": 2}) is None
    flushed = b.add({"t": 3})
    assert flushed is not None and len(flushed) == 3
    plan = poll_cadence_plan()
    assert plan["telemetry_interval_sec"] == 5
    assert plan["eufy_camera_interval_sec"] == 60


def test_gather_poll_tasks_and_pool_838_839() -> None:
    async def ok() -> str:
        return "ok"

    async def boom() -> str:
        raise TimeoutError("slow")

    res = asyncio.run(gather_poll_tasks([ok(), boom()]))
    assert res["partial_ok"] is True
    assert res["results"] == ["ok"]
    assert res["errors"] == ["TimeoutError"]
    assert shared_httpx_pool_policy()["single_shared_client"] is True


def test_env_metadata_warning_no_read_861(tmp_path: pathlib.Path) -> None:
    missing = check_env_file_metadata_warning(tmp_path / "does_not_exist.env")
    assert missing["exists"] is False
    dummy = tmp_path / "fake.env"
    dummy.write_bytes(b"")  # empty fixture; function never reads contents
    present = check_env_file_metadata_warning(dummy)
    assert present["warning"] is True


def test_backup_sha256_sidecar_877(tmp_path: pathlib.Path) -> None:
    bak = tmp_path / "context_bus.db.bak"
    bak.write_bytes(b"sqlite-backup-bytes")
    sidecar = write_backup_sha256_sidecar(bak)
    assert sidecar.exists()
    assert verify_backup_sha256_sidecar(bak) is True
    bak.write_bytes(b"tampered")
    assert verify_backup_sha256_sidecar(bak) is False


def test_lec_bill_anomaly_895() -> None:
    normal = check_lec_monthly_bill_anomaly(1500.0)
    assert normal["anomaly_alert"] is False
    high = check_lec_monthly_bill_anomaly(3200.0)
    assert high["anomaly_alert"] is True
