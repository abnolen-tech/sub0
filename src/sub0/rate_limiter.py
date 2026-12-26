"""Strict OpenRouter $0.00 token-bucket rate limiter, circuit breaker & Qwen4 failover (Wave 4 S6)."""

from __future__ import annotations

import collections
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

OPENROUTER_FREE_RPM = 20
OPENROUTER_FREE_RPD = 50
QWEN4_DEFAULT_BASE_URL = "http://127.0.0.1:8080/v1"
QWEN4_HEALTH_TIMEOUT_SEC = 0.5


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    reason: str
    rpm_used: int
    rpd_used: int
    retry_after_sec: float


class OpenRouterFreeRateLimiter:
    """Thread-safe 20 RPM / 50 RPD limiter counting BOTH successful and failed calls."""

    def __init__(
        self,
        *,
        rpm_limit: int = OPENROUTER_FREE_RPM,
        rpd_limit: int = OPENROUTER_FREE_RPD,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.rpm_limit = max(1, int(rpm_limit))
        self.rpd_limit = max(1, int(rpd_limit))
        self._now = now_fn
        self._lock = threading.Lock()
        self._minute_hits: collections.deque[float] = collections.deque()
        self._day_hits: collections.deque[float] = collections.deque()
        self._failed_calls = 0
        self._succeeded_calls = 0

    def _prune(self, now: float) -> None:
        while self._minute_hits and (now - self._minute_hits[0]) >= 60.0:
            self._minute_hits.popleft()
        while self._day_hits and (now - self._day_hits[0]) >= 86400.0:
            self._day_hits.popleft()

    def acquire(self) -> RateLimitDecision:
        """Reserve a request slot immediately (counts even if the subsequent call fails)."""
        now = self._now()
        with self._lock:
            self._prune(now)
            if len(self._day_hits) >= self.rpd_limit:
                retry_after = max(0.1, 86400.0 - (now - self._day_hits[0]))
                return RateLimitDecision(
                    allowed=False,
                    reason="rpd_exceeded",
                    rpm_used=len(self._minute_hits),
                    rpd_used=len(self._day_hits),
                    retry_after_sec=round(retry_after, 2),
                )
            if len(self._minute_hits) >= self.rpm_limit:
                retry_after = max(0.1, 60.0 - (now - self._minute_hits[0]))
                return RateLimitDecision(
                    allowed=False,
                    reason="rpm_exceeded",
                    rpm_used=len(self._minute_hits),
                    rpd_used=len(self._day_hits),
                    retry_after_sec=round(retry_after, 2),
                )
            self._minute_hits.append(now)
            self._day_hits.append(now)
            return RateLimitDecision(
                allowed=True,
                reason="ok",
                rpm_used=len(self._minute_hits),
                rpd_used=len(self._day_hits),
                retry_after_sec=0.0,
            )

    def record_outcome(self, *, ok: bool) -> None:
        with self._lock:
            if ok:
                self._succeeded_calls += 1
            else:
                self._failed_calls += 1

    def stats(self) -> dict[str, int]:
        now = self._now()
        with self._lock:
            self._prune(now)
            return {
                "rpm_used": len(self._minute_hits),
                "rpm_limit": self.rpm_limit,
                "rpd_used": len(self._day_hits),
                "rpd_limit": self.rpd_limit,
                "succeeded_calls": self._succeeded_calls,
                "failed_calls": self._failed_calls,
            }


class CircuitBreaker:
    """Thread-safe CLOSED -> OPEN -> HALF_OPEN circuit breaker."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        cooldown_sec: float = 30.0,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_sec = max(0.5, float(cooldown_sec))
        self._now = now_fn
        self._lock = threading.Lock()
        self._state = "CLOSED"
        self._failures = 0
        self._opened_at = 0.0

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == "OPEN" and (self._now() - self._opened_at) >= self.cooldown_sec:
                self._state = "HALF_OPEN"
            return self._state

    def allow_request(self) -> bool:
        st = self.state
        return st in {"CLOSED", "HALF_OPEN"}

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._state = "CLOSED"
            self._opened_at = 0.0

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._state == "HALF_OPEN" or self._failures >= self.failure_threshold:
                self._state = "OPEN"
                self._opened_at = self._now()


def probe_local_qwen4_health(
    *,
    health_url: str = "http://127.0.0.1:8080/health",
    timeout_sec: float = QWEN4_HEALTH_TIMEOUT_SEC,
) -> bool:
    """500ms direct-loopback health probe bypassing system proxies."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(health_url, method="GET")
    try:
        with opener.open(req, timeout=min(0.5, max(0.05, float(timeout_sec)))) as resp:
            return int(resp.status) == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


class FreeRouterV4:
    """Routes requests across OpenRouter $0.00 (20 RPM / 50 RPD) -> local Qwen4 failover."""

    def __init__(
        self,
        *,
        limiter: OpenRouterFreeRateLimiter | None = None,
        breaker: CircuitBreaker | None = None,
        qwen4_health_fn: Callable[[], bool] = probe_local_qwen4_health,
    ) -> None:
        self.limiter = limiter or OpenRouterFreeRateLimiter()
        self.breaker = breaker or CircuitBreaker()
        self._qwen4_health = qwen4_health_fn

    def select_provider(self) -> dict[str, Any]:
        """Choose the active zero-cost provider without ever selecting a paid API."""
        if not self.breaker.allow_request():
            if self._qwen4_health():
                return {"provider": "local_qwen4", "base_url": QWEN4_DEFAULT_BASE_URL, "reason": "openrouter_circuit_open", "cost_usd": 0.0}
            return {"provider": "none", "base_url": None, "reason": "openrouter_circuit_open_qwen4_offline", "cost_usd": 0.0}

        decision = self.limiter.acquire()
        if decision.allowed:
            return {"provider": "openrouter_free", "reason": "ok", "cost_usd": 0.0, "rpm_used": decision.rpm_used, "rpd_used": decision.rpd_used}

        if self._qwen4_health():
            return {
                "provider": "local_qwen4",
                "base_url": QWEN4_DEFAULT_BASE_URL,
                "reason": decision.reason,
                "retry_after_sec": decision.retry_after_sec,
                "cost_usd": 0.0,
            }
        return {
            "provider": "none",
            "base_url": None,
            "reason": f"{decision.reason}_qwen4_offline",
            "retry_after_sec": decision.retry_after_sec,
            "cost_usd": 0.0,
        }

    def execute_with_failover(
        self,
        *,
        openrouter_fn: Callable[[], Any],
        qwen4_fn: Callable[[], Any],
    ) -> dict[str, Any]:
        choice = self.select_provider()
        if choice["provider"] == "openrouter_free":
            try:
                res = openrouter_fn()
                self.limiter.record_outcome(ok=True)
                self.breaker.record_success()
                return {"ok": True, "provider": "openrouter_free", "result": res, "cost_usd": 0.0}
            except Exception as exc:
                self.limiter.record_outcome(ok=False)
                self.breaker.record_failure()
                if self._qwen4_health():
                    qres = qwen4_fn()
                    return {
                        "ok": True,
                        "provider": "local_qwen4",
                        "fallback_from": f"openrouter_free:{type(exc).__name__}",
                        "result": qres,
                        "cost_usd": 0.0,
                    }
                return {"ok": False, "provider": "none", "error": f"{type(exc).__name__}: {exc}", "cost_usd": 0.0}

        if choice["provider"] == "local_qwen4":
            qres = qwen4_fn()
            return {"ok": True, "provider": "local_qwen4", "fallback_reason": choice["reason"], "result": qres, "cost_usd": 0.0}

        return {"ok": False, "provider": "none", "error": choice["reason"], "cost_usd": 0.0}
