"""Epic 41: Multi-provider $0.00 failover matrix — BaseExceptionGroup 429/503 & 401/403 fail-fast."""

from __future__ import annotations

import asyncio

import pytest

from sub0.config import PaidModelBlockedError, RateLimitExceededError
from sub0.retry import is_non_retryable_error, is_transient_error, retry_async, retry_sync


class _HttpErr(Exception):
    def __init__(self, status_code: int, message: str = "") -> None:
        super().__init__(message or f"HTTP {status_code}")
        self.status_code = status_code


@pytest.mark.parametrize("code", [429, 503])
def test_exception_group_transient_detected_and_retried(code: int) -> None:
    eg = BaseExceptionGroup("batch_fail", [_HttpErr(code, f"transient {code}")])
    assert is_non_retryable_error(eg) is False
    assert is_transient_error(eg) is True

    attempts = [0]

    def op() -> str:
        attempts[0] += 1
        if attempts[0] < 3:
            raise ExceptionGroup("eg", [_HttpErr(code, f"transient {code}")])
        return "recovered_via_local_qwen4"

    res = retry_sync(op, max_retries=3, base_delay=0.0, max_delay=0.0, sleep_fn=lambda _d: None)
    assert res == "recovered_via_local_qwen4"
    assert attempts[0] == 3


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_exception_group_mixed_non_retryable_fails_fast(code: int) -> None:
    eg = BaseExceptionGroup("mixed", [_HttpErr(503, "unavailable"), _HttpErr(code, f"fatal {code}")])
    assert is_non_retryable_error(eg) is True
    assert is_transient_error(eg) is False

    attempts = [0]

    def op() -> str:
        attempts[0] += 1
        raise ExceptionGroup("eg", [_HttpErr(503, "unavailable"), _HttpErr(code, f"fatal {code}")])

    with pytest.raises(ExceptionGroup):
        retry_sync(op, max_retries=3, base_delay=0.0, max_delay=0.0, sleep_fn=lambda _d: None)
    assert attempts[0] == 1


@pytest.mark.parametrize("exc_cls", [PaidModelBlockedError, RateLimitExceededError])
def test_paid_and_rate_limit_errors_never_retried(exc_cls: type[Exception]) -> None:
    eg = BaseExceptionGroup("guard", [exc_cls("blocked")])
    assert is_non_retryable_error(eg) is True
    assert is_transient_error(eg) is False


@pytest.mark.parametrize("task_count", [2, 4, 6])
def test_parallel_batch_cloud_to_local_isolation(task_count: int) -> None:
    async def _run() -> list[dict[str, object]]:
        async def run_task(idx: int) -> dict[str, object]:
            if idx % 3 == 1:
                # Simulate 401 fail-fast isolation: sibling tasks still succeed.
                try:
                    await retry_async(
                        lambda: _raise(_HttpErr(401, "unauthorized")),
                        max_retries=2,
                        base_delay=0.0,
                        max_delay=0.0,
                        sleep_fn=_noop_sleep,
                    )
                except _HttpErr:
                    return {"id": idx, "ok": False, "route": "fail_fast_401"}
            state = {"n": 0}

            async def transient_then_local() -> str:
                state["n"] += 1
                if idx % 2 == 0 and state["n"] == 1:
                    raise _HttpErr(429, "resource_exhausted")
                return "local_qwen4"

            out = await retry_async(
                transient_then_local,
                max_retries=2,
                base_delay=0.0,
                max_delay=0.0,
                sleep_fn=_noop_sleep,
            )
            return {"id": idx, "ok": True, "route": out, "attempts": state["n"]}

        return list(await asyncio.gather(*(run_task(i) for i in range(task_count))))

    async def _noop_sleep(_d: float) -> None:
        return None

    async def _raise(exc: Exception) -> str:
        raise exc

    results = asyncio.run(_run())
    assert len(results) == task_count
    for r in results:
        if r["id"] % 3 == 1:
            assert r["ok"] is False
            assert r["route"] == "fail_fast_401"
        else:
            assert r["ok"] is True
            assert r["route"] == "local_qwen4"


@pytest.mark.parametrize(
    "msg,expected_transient",
    [
        ("429 RESOURCE_EXHAUSTED", True),
        ("503 UNAVAILABLE", True),
        ("Service Unavailable high demand", True),
        ("401 UNAUTHORIZED invalid_api_key", False),
        ("403 FORBIDDEN permission_denied", False),
        ("400 Bad Request", False),
    ],
)
def test_message_pattern_classification_matrix(msg: str, expected_transient: bool) -> None:
    assert is_transient_error(RuntimeError(msg)) is expected_transient
