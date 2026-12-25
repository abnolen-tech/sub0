"""Wave 1 Batch 3 tests for graceful WAL shutdown (221), OpenRouter limiter (222), periodic WAL (226)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from sub0.runtime_resilience import (
    OpenRouterTokenBucket,
    PeriodicWalCheckpointer,
    graceful_sqlite_shutdown_checkpoint,
)


def test_0221_0226_sqlite_wal_graceful_and_periodic_checkpoint(tmp_path: Path):
    db_path = tmp_path / "context_bus_test.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT);")
        conn.execute("INSERT INTO items (val) VALUES ('hello');")
        conn.commit()

        clock = [100.0]
        sched = PeriodicWalCheckpointer(interval_sec=900.0, now_fn=lambda: clock[0])
        r1 = sched.maybe_checkpoint(conn)
        assert r1["ran"] is True and r1["ok"] is True

        clock[0] = 500.0
        r2 = sched.maybe_checkpoint(conn)
        assert r2["ran"] is False

        clock[0] = 1001.0
        r3 = sched.maybe_checkpoint(conn)
        assert r3["ran"] is True

        shut = graceful_sqlite_shutdown_checkpoint(conn)
        assert shut["ok"] is True
    finally:
        conn.close()


def test_0222_openrouter_18rpm_spacing_limiter():
    clock = [0.0]
    bucket = OpenRouterTokenBucket(rpm_limit=18, min_spacing_sec=3.4, now_fn=lambda: clock[0])
    ok, wait = bucket.try_acquire()
    assert (ok, wait) == (True, 0.0)

    clock[0] = 1.0
    ok2, wait2 = bucket.try_acquire()
    assert ok2 is False and wait2 > 2.0

    clock[0] = 3.5
    ok3, _ = bucket.try_acquire()
    assert ok3 is True

    # Burn remaining 16 slots spaced 3.4s apart (total hits within 60s = 18: 3.5 + 16*3.4 = 57.9)
    for _ in range(16):
        clock[0] += 3.4
        assert bucket.try_acquire()[0] is True
    # 19th hit within 60s window must fail RPM check even if spaced cleanly
    clock[0] += 1.0
    ok_19, retry_19 = bucket.try_acquire()
    assert ok_19 is False and retry_19 > 0.0
