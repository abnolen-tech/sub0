"""Wave 4 Phase S6: DAG scheduler, OpenRouter 20RPM/50RPD limiter & failover tests (Epics 31–36)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from sub0.dag_scheduler import (
    CycleDetectedError,
    DagScheduler,
    DagTask,
    MissingDependencyError,
)
from sub0.rate_limiter import (
    CircuitBreaker,
    FreeRouterV4,
    OpenRouterFreeRateLimiter,
)


def test_dag_parallel_fanout_and_dependency_passing() -> None:
    """Diamond DAG: a -> {b, c, d} -> e with real parallel execution & dep results."""
    lock = threading.Lock()
    active = 0
    peak = 0

    def _root(_deps):
        return 10

    def _branch(val: int):
        def _fn(deps):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return deps["a"] + val
        return _fn

    def _join(deps):
        return deps["b"] + deps["c"] + deps["d"]

    sched = DagScheduler(
        [
            DagTask("e", _join, deps=("b", "c", "d")),
            DagTask("b", _branch(1), deps=("a",), priority=1),
            DagTask("c", _branch(2), deps=("a",), priority=2),
            DagTask("d", _branch(3), deps=("a",), priority=3),
            DagTask("a", _root, priority=10),
        ],
        max_workers=4,
    )
    res = sched.run()
    assert all(r.status == "done" for r in res.values())
    assert res["e"].value == 36
    assert peak >= 2  # genuine parallel fan-out across worker threads


def test_dag_priority_topological_order_and_cycle_detection() -> None:
    sched = DagScheduler(
        [
            DagTask("low", lambda _: 1, priority=1),
            DagTask("high", lambda _: 2, priority=10),
            DagTask("mid", lambda _: 3, priority=5),
            DagTask("sink", lambda _: 4, deps=("low", "mid", "high")),
        ]
    )
    order = sched.topological_order()
    assert order == ["high", "mid", "low", "sink"]

    with pytest.raises(CycleDetectedError):
        DagScheduler([DagTask("a", lambda _: 1, deps=("b",)), DagTask("b", lambda _: 2, deps=("a",))])
    with pytest.raises(CycleDetectedError):
        DagScheduler([DagTask("self", lambda _: 1, deps=("self",))])
    with pytest.raises(MissingDependencyError):
        DagScheduler([DagTask("orphan", lambda _: 1, deps=("ghost",))])


def test_dag_retry_budget_skip_downstream_and_checkpoint_resume(tmp_path: Path) -> None:
    calls = {"flaky": 0, "root": 0}

    def _flaky(_deps):
        calls["flaky"] += 1
        if calls["flaky"] < 3:
            raise RuntimeError("transient error")
        return "recovered"

    def _always_fail(_deps):
        raise ValueError("hard boom")

    ckpt = tmp_path / "dag_ckpt.json"
    sched = DagScheduler(
        [
            DagTask("root", lambda _: (calls.__setitem__("root", calls["root"] + 1), "ok")[1]),
            DagTask("flaky", _flaky, deps=("root",), max_retries=2),
            DagTask("bad", _always_fail, max_retries=1),
            DagTask("after_bad", lambda _: "never", deps=("bad",)),
        ],
        max_workers=2,
        checkpoint_path=ckpt,
    )
    r1 = sched.run()
    assert r1["root"].status == "done"
    assert r1["flaky"].status == "done" and r1["flaky"].attempts == 3 and r1["flaky"].value == "recovered"
    assert r1["bad"].status == "failed" and r1["bad"].attempts == 2
    assert r1["after_bad"].status == "skipped_dependency"
    assert ckpt.is_file()

    # Resume skips completed tasks from checkpoint without re-running them.
    r2 = sched.run(resume=True)
    assert r2["root"].from_checkpoint is True
    assert r2["flaky"].from_checkpoint is True
    assert calls["root"] == 1


@pytest.mark.parametrize("rpm_count", list(range(1, 25)))
def test_openrouter_rpm_limit_20_enforced(rpm_count: int) -> None:
    now = [1000.0]
    lim = OpenRouterFreeRateLimiter(rpm_limit=20, rpd_limit=50, now_fn=lambda: now[0])
    last = None
    for _ in range(rpm_count):
        last = lim.acquire()
    assert last is not None
    if rpm_count <= 20:
        assert last.allowed is True and last.rpm_used == rpm_count
    else:
        assert last.allowed is False and last.reason == "rpm_exceeded"


@pytest.mark.parametrize("fail_calls", [0, 5, 10, 20, 49, 50, 51])
def test_openrouter_rpd_50_counts_failed_calls(fail_calls: int) -> None:
    now = [1000.0]
    lim = OpenRouterFreeRateLimiter(rpm_limit=100, rpd_limit=50, now_fn=lambda: now[0])
    last = None
    for _ in range(fail_calls):
        d = lim.acquire()
        if d.allowed:
            lim.record_outcome(ok=False)
        last = d
    if fail_calls == 0:
        assert lim.stats()["rpd_used"] == 0
    elif fail_calls <= 50:
        assert last is not None and last.allowed is True
        assert lim.stats()["failed_calls"] == fail_calls
    else:
        assert last is not None and last.allowed is False and last.reason == "rpd_exceeded"
        assert lim.stats()["failed_calls"] == 50


def test_openrouter_window_rolls_after_minute_and_day() -> None:
    now = [0.0]
    lim = OpenRouterFreeRateLimiter(rpm_limit=2, rpd_limit=3, now_fn=lambda: now[0])
    assert lim.acquire().allowed is True
    assert lim.acquire().allowed is True
    assert lim.acquire().reason == "rpm_exceeded"
    now[0] = 61.0
    assert lim.acquire().allowed is True
    assert lim.acquire().reason == "rpd_exceeded"
    now[0] = 86401.0
    assert lim.acquire().allowed is True


@pytest.mark.parametrize("threshold", [1, 2, 3, 5])
def test_circuit_breaker_full_lifecycle(threshold: int) -> None:
    now = [0.0]
    cb = CircuitBreaker(failure_threshold=threshold, cooldown_sec=10.0, now_fn=lambda: now[0])
    assert cb.state == "CLOSED" and cb.allow_request() is True
    for _ in range(threshold):
        cb.record_failure()
    assert cb.state == "OPEN" and cb.allow_request() is False
    now[0] = 11.0
    assert cb.state == "HALF_OPEN" and cb.allow_request() is True
    cb.record_failure()
    assert cb.state == "OPEN"
    now[0] = 22.0
    assert cb.state == "HALF_OPEN"
    cb.record_success()
    assert cb.state == "CLOSED"


def test_free_router_v4_auto_failover_to_local_qwen4() -> None:
    lim = OpenRouterFreeRateLimiter(rpm_limit=1, rpd_limit=5, now_fn=lambda: 100.0)
    cb = CircuitBreaker(failure_threshold=2, cooldown_sec=30.0, now_fn=lambda: 100.0)
    router = FreeRouterV4(limiter=lim, breaker=cb, qwen4_health_fn=lambda: True)

    # First call fails on OpenRouter -> automatically falls back to local Qwen4 at $0.00.
    out1 = router.execute_with_failover(
        openrouter_fn=lambda: (_ for _ in ()).throw(RuntimeError("429")),
        qwen4_fn=lambda: "qwen4-ok-1",
    )
    assert out1["ok"] is True and out1["provider"] == "local_qwen4" and out1["cost_usd"] == 0.0

    # Second call hits RPM limit -> routes directly to local Qwen4.
    out2 = router.execute_with_failover(
        openrouter_fn=lambda: "never",
        qwen4_fn=lambda: "qwen4-ok-2",
    )
    assert out2["ok"] is True and out2["provider"] == "local_qwen4" and out2["result"] == "qwen4-ok-2"

    # Offline Qwen4 + exhausted OpenRouter fails closed cleanly with $0.00 spend.
    offline = FreeRouterV4(limiter=lim, breaker=cb, qwen4_health_fn=lambda: False)
    out3 = offline.execute_with_failover(openrouter_fn=lambda: "never", qwen4_fn=lambda: "never")
    assert out3["ok"] is False and out3["provider"] == "none" and out3["cost_usd"] == 0.0
