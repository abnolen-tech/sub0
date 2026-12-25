"""Wave 1 Batch 4 tests for Task Scheduler wait loop (ID 223) and per-IP limiter (ID 315)."""

from __future__ import annotations

from sub0.runtime_resilience import PerIpSlidingWindowLimiter, wait_for_interface_ready


def test_0223_wait_for_interface_ready():
    calls = [0]

    def _ready_on_third() -> bool:
        calls[0] += 1
        return calls[0] >= 3

    slept: list[float] = []
    res = wait_for_interface_ready(_ready_on_third, max_wait_sec=45.0, interval_sec=2.0, sleep_fn=slept.append)
    assert res == {"ready": True, "attempts": 3, "elapsed_sec": 4.0}
    assert slept == [2.0, 2.0]

    fail = wait_for_interface_ready(lambda: False, max_wait_sec=4.0, interval_sec=2.0, sleep_fn=lambda _s: None)
    assert fail["ready"] is False


def test_0315_per_ip_sliding_window_limiter_30rpm():
    clock = [0.0]
    lim = PerIpSlidingWindowLimiter(max_requests_per_min=30, now_fn=lambda: clock[0])
    for i in range(30):
        allowed, remaining = lim.allow("100.64.0.1")
        assert allowed is True and remaining == 29 - i
    assert lim.allow("100.64.0.1") == (False, 0)
    # Different IP is unaffected
    assert lim.allow("100.64.0.2")[0] is True
    # After 60s window slides cleanly
    clock[0] = 61.0
    assert lim.allow("100.64.0.1")[0] is True
