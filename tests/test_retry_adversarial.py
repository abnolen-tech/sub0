"""Adversarial tests for ExceptionGroup traversal and status code extraction in sub0.retry."""

from __future__ import annotations

import pytest
from google.genai import errors as genai_errors

import sub0.cli as sub0_cli
from sub0.config import PaidModelBlockedError
from sub0.retry import _extract_status_code, is_non_retryable_error, is_transient_error, retry_async


def test_exception_group_paid_model_error_fails_fast() -> None:
    grp = ExceptionGroup("adk_group", [ValueError("wrapper"), PaidModelBlockedError("paid blocked")])
    assert is_non_retryable_error(grp) is True
    assert is_transient_error(grp) is False


def test_exception_group_mixed_401_and_503_fails_fast() -> None:
    err_401 = genai_errors.APIError(401, {"error": {"code": 401, "status": "UNAUTHENTICATED", "message": "401"}})
    err_503 = genai_errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "503"}})
    grp = ExceptionGroup("mixed", [err_503, err_401])
    assert is_non_retryable_error(grp) is True
    assert is_transient_error(grp) is False


def test_exception_group_503_is_transient_and_triggers_cli_fallback() -> None:
    err_503 = genai_errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "503"}})
    grp = ExceptionGroup("nested", [RuntimeError("outer"), ExceptionGroup("inner", [err_503])])
    assert is_non_retryable_error(grp) is False
    assert is_transient_error(grp) is True
    assert sub0_cli._is_cloud_transient_fallback_error(grp) is True


def test_extract_status_code_ignores_boolean_attributes() -> None:
    class WeirdError(Exception):
        status = True
        code = False

    assert _extract_status_code(WeirdError("boom")) is None


@pytest.mark.asyncio
async def test_retry_async_retries_nested_exception_group_then_succeeds() -> None:
    attempts = 0
    err_503 = genai_errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "503"}})

    async def fake_sleep(_: float) -> None:
        return None

    async def op() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 2:
            raise ExceptionGroup("eg", [err_503])
        return "recovered"

    result = await retry_async(op, max_retries=2, sleep_fn=fake_sleep)
    assert result == "recovered"
    assert attempts == 2
