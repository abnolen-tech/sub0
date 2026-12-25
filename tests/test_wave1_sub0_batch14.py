"""Tests for Wave 1 Batch 14 Sub0 ops (IDs 611-617)."""

from __future__ import annotations

import asyncio
import pathlib
import uuid

import pytest

from sub0.wave1_batch14_ops import (
    PINNED_ADRENALIN_VERSION,
    AsyncSqliteWriteLock,
    IdempotencyKeyCache,
    audit_pyproject_dependencies,
    evaluate_amd_driver_snapshot,
    format_eastern_display,
    normalize_utc_z_timestamp,
    route_summary_with_gaming_failover,
    truncate_fts_context_to_tokens,
    validate_idempotency_key,
)


def test_truncate_fts_context_611() -> None:
    chunks = ["a" * 8000 for _ in range(5)]  # 2000 tokens each
    res = truncate_fts_context_to_tokens(chunks, max_tokens=6000)
    assert res["estimated_tokens"] <= 6000
    assert res["truncated"] is True
    assert len(res["chunks"]) == 3


def test_amd_driver_snapshot_612() -> None:
    ok = evaluate_amd_driver_snapshot(PINNED_ADRENALIN_VERSION)
    assert ok["drift_alert"] is False
    drift = evaluate_amd_driver_snapshot("26.12.1")
    assert drift["drift_alert"] is True
    assert "26.12.1" in drift["message"]


def test_audit_pyproject_dependencies_613() -> None:
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    res = audit_pyproject_dependencies(repo_root / "pyproject.toml")
    assert res["ok"] is True
    assert res["disallowed_found"] == []


def test_utc_and_eastern_timestamps_614() -> None:
    assert normalize_utc_z_timestamp("2026-12-25T10:30:00+00:00") == "2026-12-25T10:30:00Z"
    assert format_eastern_display("2026-12-25T10:30:00Z") == "2026-12-25 05:30:00 EST"
    assert format_eastern_display("2026-07-04T16:00:00Z") == "2026-07-04 12:00:00 EDT"


def test_gaming_failover_to_openrouter_615() -> None:
    online = route_summary_with_gaming_failover(
        local_qwen_online=True,
        gaming_paused=False,
        openrouter_calls_today=0,
        local_fn=lambda: "local-ok",
        openrouter_fn=lambda: "cloud-ok",
    )
    assert online["provider"] == "local_qwen4"
    assert online["output"] == "local-ok"

    paused = route_summary_with_gaming_failover(
        local_qwen_online=False,
        gaming_paused=True,
        openrouter_calls_today=12,
        local_fn=lambda: "local-ok",
        openrouter_fn=lambda: "cloud-ok",
    )
    assert paused["provider"] == "openrouter_free"
    assert paused["failover"] is True
    assert paused["quota_blocked"] is False

    capped = route_summary_with_gaming_failover(
        local_qwen_online=False,
        gaming_paused=True,
        openrouter_calls_today=50,
        local_fn=lambda: "local-ok",
        openrouter_fn=lambda: "cloud-ok",
    )
    assert capped["provider"] == "deferred_quota"
    assert capped["quota_blocked"] is True


def test_async_sqlite_write_lock_616() -> None:
    order: list[str] = []

    async def _run() -> None:
        lock = AsyncSqliteWriteLock()

        async def worker(label: str) -> None:
            await lock.run(lambda: order.append(label))

        await asyncio.gather(worker("a"), worker("b"), worker("c"))
        assert lock.write_count == 3

    asyncio.run(_run())
    assert sorted(order) == ["a", "b", "c"]


def test_idempotency_key_validation_and_cache_617() -> None:
    with pytest.raises(ValueError):
        validate_idempotency_key("not-a-uuid")
    t = [10.0]
    cache = IdempotencyKeyCache(ttl_sec=60.0, now_fn=lambda: t[0])
    key = str(uuid.uuid4())
    assert cache.lookup(key) is None
    cache.store(key, {"ok": True, "action": "scene"})
    assert cache.lookup(key) == {"ok": True, "action": "scene"}
    t[0] = 71.0
    assert cache.lookup(key) is None
