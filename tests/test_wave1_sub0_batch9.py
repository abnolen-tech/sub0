"""Unit tests for Wave 1 Batch 9 Sub0 runtime limits, NVMe spare alert & schema header."""

from __future__ import annotations

import asyncio

from sub0.wave1_runtime_limits import (
    EUFY_SNAPSHOT_CONCURRENCY,
    MAX_SQL_RESULT_ROWS,
    QWEN4_READ_TIMEOUT_SEC,
    SUB0_SCHEMA_VERSION_HEADER,
    HaWebSocketHealthCounter,
    apply_schema_version_header,
    clamp_sql_limit,
    create_eufy_snapshot_semaphore,
    evaluate_nvme_spare_health,
    get_qwen4_timeout_budget,
)


def test_nvme_spare_health_id506() -> None:
    assert evaluate_nvme_spare_health(95)["alert"] is False
    low = evaluate_nvme_spare_health(88.5)
    assert low["alert"] is True
    assert low["priority"] == "P1"
    assert evaluate_nvme_spare_health(None)["status"] == "unknown"


def test_ha_ws_health_counter_id507() -> None:
    ctr = HaWebSocketHealthCounter()
    ctr.record_disconnect()
    ctr.record_reconnect()
    ctr.record_reconnect()
    assert ctr.to_healthz() == {"ha_ws_disconnect_count": 1, "ha_ws_reconnect_count": 2}


def test_timeout_schema_header_and_sql_limit_id509_id510_id512() -> None:
    budget = get_qwen4_timeout_budget(read_sec=120.0)
    assert budget["read"] == QWEN4_READ_TIMEOUT_SEC == 25.0
    hdrs = apply_schema_version_header({"Content-Type": "application/json"}, version=2)
    assert hdrs[SUB0_SCHEMA_VERSION_HEADER] == "2"
    assert clamp_sql_limit(999) == MAX_SQL_RESULT_ROWS == 200
    assert clamp_sql_limit(-5) == 50
    assert clamp_sql_limit(25) == 25


def test_eufy_snapshot_semaphore_cap_id514() -> None:
    async def _run() -> int:
        sem = create_eufy_snapshot_semaphore(8)
        active = 0
        peak = 0

        async def _worker() -> None:
            nonlocal active, peak
            async with sem:
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.01)
                active -= 1

        await asyncio.gather(*[_worker() for _ in range(6)])
        return peak

    assert asyncio.run(_run()) == EUFY_SNAPSHOT_CONCURRENCY == 2
