"""Transient retry helpers with bounded exponential backoff and fail-fast guards."""

from __future__ import annotations

import asyncio
import random
import re
import sys
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

from sub0.config import PaidModelBlockedError, RateLimitExceededError

T = TypeVar("T")

NON_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({400, 401, 403, 404})
TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({429, 503})

_NON_RETRYABLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(400|401|403|404)\b"),
    re.compile(
        r"(bad request|unauthorized|forbidden|not found|invalid_api_key|permission_denied)",
        re.IGNORECASE,
    ),
)

_TRANSIENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(429|503)\b"),
    re.compile(
        r"(unavailable|resource_exhausted|too many requests|high demand|service unavailable)",
        re.IGNORECASE,
    ),
)


def _iter_exception_chain(exc: BaseException):
    """Yield exc, its __cause__/__context__ chain, and any nested ExceptionGroup children."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            for child in reversed(current.exceptions):
                if id(child) not in seen:
                    stack.append(child)
        if current.__context__ is not None and id(current.__context__) not in seen:
            stack.append(current.__context__)
        if current.__cause__ is not None and id(current.__cause__) not in seen:
            stack.append(current.__cause__)


def _extract_status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def is_non_retryable_error(exc: BaseException) -> bool:
    """Return True for errors that must fail fast without retrying."""
    for current in _iter_exception_chain(exc):
        if isinstance(current, (PaidModelBlockedError, RateLimitExceededError)):
            return True
        status = _extract_status_code(current)
        if status in NON_RETRYABLE_STATUS_CODES:
            return True
        msg = str(current)
        if any(pattern.search(msg) for pattern in _NON_RETRYABLE_PATTERNS):
            return True
    return False


def is_transient_error(exc: BaseException) -> bool:
    """Return True if exc is a transient HTTP 429 or 503/UNAVAILABLE error."""
    if is_non_retryable_error(exc):
        return False
    for current in _iter_exception_chain(exc):
        status = _extract_status_code(current)
        if status in TRANSIENT_STATUS_CODES:
            return True
        msg = str(current)
        if any(pattern.search(msg) for pattern in _TRANSIENT_PATTERNS):
            return True
    return False


def compute_backoff_delay(
    attempt: int,
    *,
    base_delay: float = 1.0,
    max_delay: float = 16.0,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> float:
    """Compute bounded exponential backoff delay with jitter."""
    raw = min(max_delay, base_delay * (2**attempt))
    jitter = jitter_fn(0.0, min(0.5, raw * 0.2))
    return min(max_delay, max(0.0, raw + jitter))


async def retry_async(
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 16.0,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> T:
    """Run an async operation with bounded exponential backoff on transient 429/503 errors."""
    for attempt in range(max_retries + 1):
        try:
            return await operation()
        except Exception as exc:
            if attempt >= max_retries or not is_transient_error(exc):
                raise
            delay = compute_backoff_delay(
                attempt,
                base_delay=base_delay,
                max_delay=max_delay,
                jitter_fn=jitter_fn,
            )
            print(
                f"[retry {attempt + 1}/{max_retries}] Transient error; retrying in {delay:.2f}s...",
                file=sys.stderr,
            )
            await sleep_fn(delay)
    raise RuntimeError("Unreachable retry loop exit")


def retry_sync(
    operation: Callable[[], T],
    *,
    max_retries: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 16.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> T:
    """Run a sync operation with bounded exponential backoff on transient 429/503 errors."""
    for attempt in range(max_retries + 1):
        try:
            return operation()
        except Exception as exc:
            if attempt >= max_retries or not is_transient_error(exc):
                raise
            delay = compute_backoff_delay(
                attempt,
                base_delay=base_delay,
                max_delay=max_delay,
                jitter_fn=jitter_fn,
            )
            print(
                f"[retry {attempt + 1}/{max_retries}] Transient error; retrying in {delay:.2f}s...",
                file=sys.stderr,
            )
            sleep_fn(delay)
    raise RuntimeError("Unreachable retry loop exit")
