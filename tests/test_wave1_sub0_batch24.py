"""Tests for Wave 1 Batch 24 Sub0 performance tuning (IDs 931-933)."""

from __future__ import annotations

import sqlite3

from sub0.wave1_batch24_perf import (
    apply_sqlite_perf_pragmas,
    cap_openrouter_request_params,
    should_gzip_sub0_payload,
)


def test_openrouter_max_tokens_and_gzip_931_932() -> None:
    capped = cap_openrouter_request_params(2048, automated=True)
    assert capped["max_tokens"] == 512 and capped["capped"] is True
    manual = cap_openrouter_request_params(1024, automated=False)
    assert manual["max_tokens"] == 1024 and manual["capped"] is False
    assert should_gzip_sub0_payload(1024) is True
    assert should_gzip_sub0_payload(512) is False


def test_sqlite_perf_pragmas_933() -> None:
    conn = sqlite3.connect(":memory:")
    res = apply_sqlite_perf_pragmas(conn)
    assert res["cache_size"] == -16000
    assert res["temp_store"] == 2  # MEMORY
    conn.close()
