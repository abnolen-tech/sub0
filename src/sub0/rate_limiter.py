"""Strict OpenRouter $0.00 token-bucket rate limiter, circuit breaker & Qwen4 failover (Wave 4 S6)."""

from __future__ import annotations

import collections
import ipaddress
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from sub0.privacy import enforce_google_ai_studio_privacy

OPENROUTER_FREE_RPM = 20
OPENROUTER_FREE_RPD = 50
# Groq free-tier ceilings effective Dec 14, 2026
GROQ_FREE_RPM = 10
GROQ_FREE_RPD = 100
GROQ_FREE_TPM = 8_000
GROQ_FREE_TPD = 200_000
GROQ_FREE_MODEL_ID = "groq/openai/gpt-oss-20b"
GROQ_FREE_CONTEXT_WINDOW = 32768
GOOGLE_AI_STUDIO_FREE_MODEL_ID = "gemini-2.5-flash"
GOOGLE_AI_STUDIO_FREE_CONTEXT_WINDOW = 131072
QWEN4_DEFAULT_BASE_URL = "http://127.0.0.1:8080/v1"
QWEN4_DEFAULT_HEALTH_URL = "http://127.0.0.1:8080/health"
QWEN4_HEALTH_TIMEOUT_SEC = 0.5
QWEN4_MODEL_ID = "Qwen4-35B-A3B"
QWEN4_DEFAULT_CONTEXT_WINDOW = 32768
OPENROUTER_FREE_MODEL_ID = "openrouter/openrouter/free"
OPENROUTER_FREE_CONTEXT_WINDOW = 131072
DEFAULT_NO_PROXY = "127.0.0.1,localhost"
DEFAULT_ALLOWED_FAILS = 3
DEFAULT_COOLDOWN_TIME_SEC = 30.0

_PAID_MODEL_GUARD_RE = re.compile(
    r"(gemini-4-neon|(^|[-_/])(pro|ultra|gpt-4[a-z0-9.]*|gpt-5[a-z0-9.]*|o1|o3|o4|claude)($|[-_/])|imagen|veo|argon|carbon)",
    re.IGNORECASE,
)
_RETIRED_PROVIDER_GUARD_RE = re.compile(
    r"(^|[-_/])github[-_]?models?($|[-_/])|models\.inference\.ai\.azure\.com",
    re.IGNORECASE,
)
_ALLOWED_GOOGLE_AI_STUDIO_FREE_MODELS: frozenset[str] = frozenset(
    {
        "gemini-4-hydrogen",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
        "gemini-2.0-flash-lite",
        "gemma-3-27b-it",
        "gemma-3-12b-it",
        "gemma-3-4b-it",
    }
)
_ALLOWED_GROQ_FREE_MODELS: frozenset[str] = frozenset(
    {
        "openai/gpt-oss-20b",
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
        "llama-3.3-70b-versatile",
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "qwen/qwen3-32b",
        "gemma2-9b-it",
        "deepseek-r1-distill-llama-70b",
    }
)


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


class GroqFreeRateLimiter:
    """Thread-safe Groq Dec 14, 2026 free-tier limiter (10 RPM / 100 RPD, 8K TPM / 200K TPD)."""

    def __init__(
        self,
        *,
        rpm_limit: int = GROQ_FREE_RPM,
        rpd_limit: int = GROQ_FREE_RPD,
        tpm_limit: int = GROQ_FREE_TPM,
        tpd_limit: int = GROQ_FREE_TPD,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.rpm_limit = max(1, int(rpm_limit))
        self.rpd_limit = max(1, int(rpd_limit))
        self.tpm_limit = max(1, int(tpm_limit))
        self.tpd_limit = max(1, int(tpd_limit))
        self._now = now_fn
        self._lock = threading.Lock()
        self._minute_hits: collections.deque[tuple[float, int]] = collections.deque()
        self._day_hits: collections.deque[tuple[float, int]] = collections.deque()
        self._failed_calls = 0
        self._succeeded_calls = 0

    def _prune(self, now: float) -> None:
        while self._minute_hits and (now - self._minute_hits[0][0]) >= 60.0:
            self._minute_hits.popleft()
        while self._day_hits and (now - self._day_hits[0][0]) >= 86400.0:
            self._day_hits.popleft()

    def _used_tokens(self) -> tuple[int, int]:
        tpm = sum(tok for _, tok in self._minute_hits)
        tpd = sum(tok for _, tok in self._day_hits)
        return tpm, tpd

    def acquire(self, *, estimated_tokens: int = 0) -> RateLimitDecision:
        """Reserve a Groq free-tier request + token slot (counts both succeeded and failed calls)."""
        tokens = max(0, int(estimated_tokens))
        now = self._now()
        with self._lock:
            self._prune(now)
            tpm_used, tpd_used = self._used_tokens()
            if len(self._day_hits) >= self.rpd_limit:
                retry_after = max(0.1, 86400.0 - (now - self._day_hits[0][0]))
                return RateLimitDecision(
                    allowed=False,
                    reason="groq_rpd_exceeded",
                    rpm_used=len(self._minute_hits),
                    rpd_used=len(self._day_hits),
                    retry_after_sec=round(retry_after, 2),
                )
            if len(self._minute_hits) >= self.rpm_limit:
                retry_after = max(0.1, 60.0 - (now - self._minute_hits[0][0]))
                return RateLimitDecision(
                    allowed=False,
                    reason="groq_rpm_exceeded",
                    rpm_used=len(self._minute_hits),
                    rpd_used=len(self._day_hits),
                    retry_after_sec=round(retry_after, 2),
                )
            if tokens > 0 and (tpd_used + tokens) > self.tpd_limit:
                retry_after = max(0.1, 86400.0 - (now - self._day_hits[0][0])) if self._day_hits else 60.0
                return RateLimitDecision(
                    allowed=False,
                    reason="groq_tpd_exceeded",
                    rpm_used=len(self._minute_hits),
                    rpd_used=len(self._day_hits),
                    retry_after_sec=round(retry_after, 2),
                )
            if tokens > 0 and (tpm_used + tokens) > self.tpm_limit:
                retry_after = max(0.1, 60.0 - (now - self._minute_hits[0][0])) if self._minute_hits else 60.0
                return RateLimitDecision(
                    allowed=False,
                    reason="groq_tpm_exceeded",
                    rpm_used=len(self._minute_hits),
                    rpd_used=len(self._day_hits),
                    retry_after_sec=round(retry_after, 2),
                )
            self._minute_hits.append((now, tokens))
            self._day_hits.append((now, tokens))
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
            tpm_used, tpd_used = self._used_tokens()
            return {
                "rpm_used": len(self._minute_hits),
                "rpm_limit": self.rpm_limit,
                "rpd_used": len(self._day_hits),
                "rpd_limit": self.rpd_limit,
                "tpm_used": tpm_used,
                "tpm_limit": self.tpm_limit,
                "tpd_used": tpd_used,
                "tpd_limit": self.tpd_limit,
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


# ---------------------------------------------------------------------------
# Wave 5 Phase W5-6 (Epics 31-36):
# Pure-stdlib LiteLLM-pattern Local-First Circuit Breaker & Context Router
# Zero `litellm` package dependency. Strict $0.00 and loopback enforcement.
# ---------------------------------------------------------------------------


def _estimate_tokens_fast(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _is_strict_loopback_url(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    if host in {"127.0.0.1", "localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def ensure_loopback_no_proxy(env: dict[str, str] | None = None) -> str:
    """Ensure NO_PROXY includes 127.0.0.1 and localhost without duplicating entries."""
    target = os.environ if env is None else env
    existing_raw = target.get("NO_PROXY") or target.get("no_proxy") or ""
    items = [part.strip() for part in existing_raw.split(",") if part.strip()]
    seen_lower = {item.lower() for item in items}
    for required in ("127.0.0.1", "localhost"):
        if required not in seen_lower:
            items.append(required)
            seen_lower.add(required)
    merged = ",".join(items)
    target["NO_PROXY"] = merged
    return merged


@dataclass(frozen=True)
class DeploymentEndpoint:
    """Zero-cost router deployment descriptor (LiteLLM-pattern fields, pure stdlib)."""

    name: str
    model: str
    base_url: str | None
    context_window: int
    max_output_tokens: int = 4096
    is_local: bool = False
    health_url: str | None = None
    cost_per_call_usd: float = 0.0
    allowed_fails: int = DEFAULT_ALLOWED_FAILS
    cooldown_time: float = DEFAULT_COOLDOWN_TIME_SEC
    priority: int = 0

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("DeploymentEndpoint.name cannot be empty.")
        if float(self.cost_per_call_usd) != 0.0:
            raise ValueError(f"Deployment {self.name!r} violates $0.00 spend policy (cost={self.cost_per_call_usd}).")
        if _RETIRED_PROVIDER_GUARD_RE.search(self.name) or _RETIRED_PROVIDER_GUARD_RE.search(self.model):
            raise ValueError(
                f"Deployment {self.name!r} uses retired provider GitHub Models (shut down Jul 2026)."
            )
        if self.base_url and _RETIRED_PROVIDER_GUARD_RE.search(self.base_url):
            raise ValueError(
                f"Deployment {self.name!r} base_url targets retired GitHub Models endpoint: {self.base_url!r}."
            )
        if _PAID_MODEL_GUARD_RE.search(self.model):
            raise ValueError(f"Deployment {self.name!r} uses blocked paid model pattern: {self.model!r}.")
        if self.is_local:
            if not self.base_url or not _is_strict_loopback_url(self.base_url):
                raise ValueError(
                    f"Local deployment {self.name!r} must bind strictly to loopback, got {self.base_url!r}."
                )
            if self.health_url and not _is_strict_loopback_url(self.health_url):
                raise ValueError(
                    f"Local deployment {self.name!r} health_url must be loopback, got {self.health_url!r}."
                )
        else:
            is_openrouter_free = self.model == OPENROUTER_FREE_MODEL_ID or self.model.endswith(":free")
            is_groq_free = self.model.startswith("groq/") and self.model.removeprefix("groq/") in _ALLOWED_GROQ_FREE_MODELS
            gemini_norm = self.model.removeprefix("gemini/").removeprefix("google/")
            is_google_free = gemini_norm in _ALLOWED_GOOGLE_AI_STUDIO_FREE_MODELS
            if not (is_openrouter_free or is_groq_free or is_google_free):
                raise ValueError(
                    f"Cloud fallback deployment {self.name!r} must be a verified ':free' or $0.00 allowlisted model, got {self.model!r}."
                )
        if self.context_window <= 0 or self.max_output_tokens <= 0:
            raise ValueError("context_window and max_output_tokens must be positive integers.")
        if self.allowed_fails < 1:
            raise ValueError("allowed_fails must be >= 1.")
        if self.cooldown_time < 0.0:
            raise ValueError("cooldown_time must be >= 0.")


@dataclass(frozen=True)
class PreCallCheckResult:
    """Result of pre-call health, context-window, cost, proxy, and rate-limit checks."""

    deployment: str
    passed: bool
    reason: str
    estimated_input_tokens: int
    requested_output_tokens: int
    total_tokens_needed: int
    context_window: int
    health_ok: bool | None = None
    no_proxy_ok: bool = True


@dataclass(frozen=True)
class RouteDecision:
    """Structured routing decision emitted by LocalFirstRouterV5."""

    selected: str | None
    model: str | None
    base_url: str | None
    reason: str
    cost_usd: float
    fallback_chain: tuple[str, ...]
    pre_call_checks: tuple[PreCallCheckResult, ...]
    context_fallback_triggered: bool = False
    circuit_state_snapshot: dict[str, str] = field(default_factory=dict)


class CooldownTracker:
    """Per-deployment LiteLLM-pattern allowed_fails / cooldown_time circuit breaker."""

    def __init__(
        self,
        *,
        allowed_fails: int = DEFAULT_ALLOWED_FAILS,
        cooldown_time: float = DEFAULT_COOLDOWN_TIME_SEC,
        now_fn: Callable[[], float] = time.monotonic,
        history_limit: int = 100,
    ) -> None:
        self.allowed_fails = max(1, int(allowed_fails))
        self.cooldown_time = max(0.0, float(cooldown_time))
        self._now = now_fn
        self._lock = threading.Lock()
        self._state = "CLOSED"
        self._consecutive_fails = 0
        self._total_fails = 0
        self._total_successes = 0
        self._opened_at: float | None = None
        self._half_open_probe_in_flight = False
        self._error_counts: dict[str, int] = {}
        self._history: collections.deque[dict[str, Any]] = collections.deque(maxlen=max(10, int(history_limit)))

    def _refresh_state_locked(self, now: float) -> str:
        if self._state == "OPEN" and self._opened_at is not None:
            if (now - self._opened_at) >= self.cooldown_time:
                self._state = "HALF_OPEN"
                self._half_open_probe_in_flight = False
        return self._state

    @property
    def state(self) -> str:
        with self._lock:
            return self._refresh_state_locked(self._now())

    def remaining_cooldown_sec(self) -> float:
        with self._lock:
            now = self._now()
            st = self._refresh_state_locked(now)
            if st != "OPEN" or self._opened_at is None:
                return 0.0
            return round(max(0.0, self.cooldown_time - (now - self._opened_at)), 3)

    def allow_call(self, *, claim_probe: bool = False) -> bool:
        with self._lock:
            st = self._refresh_state_locked(self._now())
            if st == "CLOSED":
                return True
            if st == "HALF_OPEN":
                if self._half_open_probe_in_flight:
                    return False
                if claim_probe:
                    self._half_open_probe_in_flight = True
                return True
            return False

    def record_success(self) -> None:
        now = self._now()
        with self._lock:
            self._state = "CLOSED"
            self._consecutive_fails = 0
            self._total_successes += 1
            self._opened_at = None
            self._half_open_probe_in_flight = False
            self._history.append({"ts": now, "outcome": "success", "state": "CLOSED"})

    def record_failure(self, *, error_kind: str = "error", detail: str = "") -> str:
        now = self._now()
        kind = str(error_kind or "error").strip().lower()
        with self._lock:
            self._consecutive_fails += 1
            self._total_fails += 1
            self._error_counts[kind] = self._error_counts.get(kind, 0) + 1
            if self._state == "HALF_OPEN" or self._consecutive_fails >= self.allowed_fails:
                self._state = "OPEN"
                self._opened_at = now
                self._half_open_probe_in_flight = False
            self._history.append(
                {
                    "ts": now,
                    "outcome": "failure",
                    "error_kind": kind,
                    "detail": str(detail)[:200],
                    "state": self._state,
                }
            )
            return self._state

    def reset(self) -> None:
        with self._lock:
            self._state = "CLOSED"
            self._consecutive_fails = 0
            self._opened_at = None
            self._half_open_probe_in_flight = False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            st = self._refresh_state_locked(now)
            rem = 0.0
            if st == "OPEN" and self._opened_at is not None:
                rem = round(max(0.0, self.cooldown_time - (now - self._opened_at)), 3)
            return {
                "state": st,
                "allowed_fails": self.allowed_fails,
                "cooldown_time": self.cooldown_time,
                "consecutive_fails": self._consecutive_fails,
                "remaining_cooldown_sec": rem,
                "total_successes": self._total_successes,
                "total_fails": self._total_fails,
                "error_counts": dict(self._error_counts),
                "history_len": len(self._history),
            }


def default_qwen4_endpoint(
    *,
    allowed_fails: int = DEFAULT_ALLOWED_FAILS,
    cooldown_time: float = DEFAULT_COOLDOWN_TIME_SEC,
    context_window: int = QWEN4_DEFAULT_CONTEXT_WINDOW,
) -> DeploymentEndpoint:
    return DeploymentEndpoint(
        name="local_qwen4",
        model=QWEN4_MODEL_ID,
        base_url=QWEN4_DEFAULT_BASE_URL,
        health_url=QWEN4_DEFAULT_HEALTH_URL,
        context_window=context_window,
        max_output_tokens=4096,
        is_local=True,
        cost_per_call_usd=0.0,
        allowed_fails=allowed_fails,
        cooldown_time=cooldown_time,
        priority=0,
    )


def default_openrouter_free_endpoint(
    *,
    allowed_fails: int = DEFAULT_ALLOWED_FAILS,
    cooldown_time: float = DEFAULT_COOLDOWN_TIME_SEC,
    context_window: int = OPENROUTER_FREE_CONTEXT_WINDOW,
) -> DeploymentEndpoint:
    return DeploymentEndpoint(
        name="openrouter_free",
        model=OPENROUTER_FREE_MODEL_ID,
        base_url="https://openrouter.ai/api/v1",
        health_url=None,
        context_window=context_window,
        max_output_tokens=8192,
        is_local=False,
        cost_per_call_usd=0.0,
        allowed_fails=allowed_fails,
        cooldown_time=cooldown_time,
        priority=10,
    )


def default_groq_free_endpoint(
    *,
    allowed_fails: int = DEFAULT_ALLOWED_FAILS,
    cooldown_time: float = DEFAULT_COOLDOWN_TIME_SEC,
    context_window: int = GROQ_FREE_CONTEXT_WINDOW,
) -> DeploymentEndpoint:
    return DeploymentEndpoint(
        name="groq_free",
        model=GROQ_FREE_MODEL_ID,
        base_url="https://api.groq.com/openai/v1",
        health_url=None,
        context_window=context_window,
        max_output_tokens=4096,
        is_local=False,
        cost_per_call_usd=0.0,
        allowed_fails=allowed_fails,
        cooldown_time=cooldown_time,
        priority=5,
    )


def default_google_ai_studio_free_endpoint(
    *,
    allowed_fails: int = DEFAULT_ALLOWED_FAILS,
    cooldown_time: float = DEFAULT_COOLDOWN_TIME_SEC,
    context_window: int = GOOGLE_AI_STUDIO_FREE_CONTEXT_WINDOW,
) -> DeploymentEndpoint:
    return DeploymentEndpoint(
        name="google_ai_studio_free",
        model=GOOGLE_AI_STUDIO_FREE_MODEL_ID,
        base_url="https://generativelanguage.googleapis.com/v1beta",
        health_url=None,
        context_window=context_window,
        max_output_tokens=8192,
        is_local=False,
        cost_per_call_usd=0.0,
        allowed_fails=allowed_fails,
        cooldown_time=cooldown_time,
        priority=15,
    )


def _classify_error_kind(exc: BaseException) -> str:
    msg = f"{type(exc).__name__} {exc}".lower()
    if "context" in msg and ("length" in msg or "window" in msg or "overflow" in msg or "token" in msg):
        return "context_window"
    if "429" in msg or "rate limit" in msg or "quota" in msg:
        return "rate_limit"
    if "timeout" in msg or "timed out" in msg:
        return "timeout"
    if "connection" in msg or "refused" in msg or "unreachable" in msg:
        return "connection"
    return "error"


class LocalFirstRouterV5:
    """Pure-stdlib LiteLLM-pattern local-first router (Qwen4-35B-A3B -> OpenRouter $0.00).

    Features:
      - allowed_fails / cooldown_time circuit breakers per deployment
      - enable_pre_call_checks (NO_PROXY, 500ms /health, context fit, rate-limit check)
      - context_window_fallbacks (overflow on local Qwen4 routes to larger-context free tier)
      - OpenRouter 20 RPM / 50 RPD counting BOTH succeeded and failed requests
      - Strict $0.00 enforcement and zero `litellm` package dependency
    """

    def __init__(
        self,
        *,
        deployments: list[DeploymentEndpoint] | None = None,
        allowed_fails: int = DEFAULT_ALLOWED_FAILS,
        cooldown_time: float = DEFAULT_COOLDOWN_TIME_SEC,
        enable_pre_call_checks: bool = True,
        context_window_fallbacks: Mapping[str, list[str]] | None = None,
        openrouter_limiter: OpenRouterFreeRateLimiter | None = None,
        groq_limiter: GroqFreeRateLimiter | None = None,
        qwen4_health_fn: Callable[[], bool] | None = None,
        now_fn: Callable[[], float] = time.monotonic,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.allowed_fails = max(1, int(allowed_fails))
        self.cooldown_time = max(0.0, float(cooldown_time))
        self.enable_pre_call_checks = bool(enable_pre_call_checks)
        self._now = now_fn
        self._env = env

        deps = deployments or [
            default_qwen4_endpoint(allowed_fails=self.allowed_fails, cooldown_time=self.cooldown_time),
            default_openrouter_free_endpoint(allowed_fails=self.allowed_fails, cooldown_time=self.cooldown_time),
        ]
        self.deployments: dict[str, DeploymentEndpoint] = {}
        for dep in sorted(deps, key=lambda d: d.priority):
            if dep.name in self.deployments:
                raise ValueError(f"Duplicate deployment name: {dep.name!r}")
            self.deployments[dep.name] = dep

        self.trackers: dict[str, CooldownTracker] = {
            name: CooldownTracker(
                allowed_fails=dep.allowed_fails,
                cooldown_time=dep.cooldown_time,
                now_fn=now_fn,
            )
            for name, dep in self.deployments.items()
        }
        self.context_window_fallbacks: dict[str, list[str]] = (
            {k: list(v) for k, v in context_window_fallbacks.items()}
            if context_window_fallbacks is not None
            else {"local_qwen4": ["openrouter_free"]}
        )
        self.openrouter_limiter = openrouter_limiter or OpenRouterFreeRateLimiter()
        self.groq_limiter = groq_limiter or GroqFreeRateLimiter()
        self._qwen4_health = qwen4_health_fn or (
            lambda: probe_local_qwen4_health(
                health_url=QWEN4_DEFAULT_HEALTH_URL,
                timeout_sec=QWEN4_HEALTH_TIMEOUT_SEC,
            )
        )
        self._lock = threading.Lock()
        self._route_log: collections.deque[dict[str, Any]] = collections.deque(maxlen=200)

    def _no_proxy_ok(self) -> bool:
        source = os.environ if self._env is None else self._env
        raw = source.get("NO_PROXY") or source.get("no_proxy") or ""
        parts = {p.strip().lower() for p in raw.split(",") if p.strip()}
        return {"127.0.0.1", "localhost"}.issubset(parts)

    @staticmethod
    def _deployment_kind(dep: DeploymentEndpoint) -> str:
        if dep.is_local:
            return "local"
        low_name = dep.name.lower()
        low_model = dep.model.lower()
        if low_model.startswith("groq/") or "groq" in low_name:
            return "groq"
        gemini_norm = low_model.removeprefix("gemini/").removeprefix("google/")
        if gemini_norm in _ALLOWED_GOOGLE_AI_STUDIO_FREE_MODELS or "google" in low_name or "gemini" in low_name:
            return "google_ai_studio"
        return "openrouter"

    def pre_call_check(
        self,
        deployment_name: str,
        *,
        prompt_tokens: int,
        max_output_tokens: int = 1024,
        check_health: bool = True,
        require_no_proxy: bool = False,
        prompt: str = "",
        privacy_tag: str = "green",
    ) -> PreCallCheckResult:
        dep = self.deployments[deployment_name]
        needed = max(0, int(prompt_tokens)) + max(0, int(max_output_tokens))
        no_proxy_ok = self._no_proxy_ok() if dep.is_local else True

        if require_no_proxy and dep.is_local and not no_proxy_ok:
            return PreCallCheckResult(
                deployment=deployment_name,
                passed=False,
                reason="missing_loopback_no_proxy",
                estimated_input_tokens=prompt_tokens,
                requested_output_tokens=max_output_tokens,
                total_tokens_needed=needed,
                context_window=dep.context_window,
                health_ok=None,
                no_proxy_ok=False,
            )

        if needed > dep.context_window:
            return PreCallCheckResult(
                deployment=deployment_name,
                passed=False,
                reason="context_window_exceeded",
                estimated_input_tokens=prompt_tokens,
                requested_output_tokens=max_output_tokens,
                total_tokens_needed=needed,
                context_window=dep.context_window,
                health_ok=None,
                no_proxy_ok=no_proxy_ok,
            )

        if int(max_output_tokens) > dep.max_output_tokens:
            return PreCallCheckResult(
                deployment=deployment_name,
                passed=False,
                reason="max_output_tokens_exceeded",
                estimated_input_tokens=prompt_tokens,
                requested_output_tokens=max_output_tokens,
                total_tokens_needed=needed,
                context_window=dep.context_window,
                health_ok=None,
                no_proxy_ok=no_proxy_ok,
            )

        health_ok: bool | None = None
        if dep.is_local and check_health:
            health_ok = bool(self._qwen4_health())
            if not health_ok:
                return PreCallCheckResult(
                    deployment=deployment_name,
                    passed=False,
                    reason="local_health_failed",
                    estimated_input_tokens=prompt_tokens,
                    requested_output_tokens=max_output_tokens,
                    total_tokens_needed=needed,
                    context_window=dep.context_window,
                    health_ok=False,
                    no_proxy_ok=no_proxy_ok,
                )

        if not dep.is_local:
            kind = self._deployment_kind(dep)
            if kind == "google_ai_studio":
                allowed_priv, priv_reason = enforce_google_ai_studio_privacy(
                    prompt, privacy_tag=privacy_tag
                )
                if not allowed_priv:
                    return PreCallCheckResult(
                        deployment=deployment_name,
                        passed=False,
                        reason=f"privacy_guard_blocked:{priv_reason}",
                        estimated_input_tokens=prompt_tokens,
                        requested_output_tokens=max_output_tokens,
                        total_tokens_needed=needed,
                        context_window=dep.context_window,
                        health_ok=None,
                        no_proxy_ok=True,
                    )
            elif kind == "groq":
                gst = self.groq_limiter.stats()
                if gst["rpd_used"] >= gst["rpd_limit"]:
                    return PreCallCheckResult(
                        deployment=deployment_name,
                        passed=False,
                        reason="groq_rpd_exceeded",
                        estimated_input_tokens=prompt_tokens,
                        requested_output_tokens=max_output_tokens,
                        total_tokens_needed=needed,
                        context_window=dep.context_window,
                        health_ok=None,
                        no_proxy_ok=True,
                    )
                if gst["rpm_used"] >= gst["rpm_limit"]:
                    return PreCallCheckResult(
                        deployment=deployment_name,
                        passed=False,
                        reason="groq_rpm_exceeded",
                        estimated_input_tokens=prompt_tokens,
                        requested_output_tokens=max_output_tokens,
                        total_tokens_needed=needed,
                        context_window=dep.context_window,
                        health_ok=None,
                        no_proxy_ok=True,
                    )
                if (gst["tpd_used"] + needed) > gst["tpd_limit"]:
                    return PreCallCheckResult(
                        deployment=deployment_name,
                        passed=False,
                        reason="groq_tpd_exceeded",
                        estimated_input_tokens=prompt_tokens,
                        requested_output_tokens=max_output_tokens,
                        total_tokens_needed=needed,
                        context_window=dep.context_window,
                        health_ok=None,
                        no_proxy_ok=True,
                    )
                if (gst["tpm_used"] + needed) > gst["tpm_limit"]:
                    return PreCallCheckResult(
                        deployment=deployment_name,
                        passed=False,
                        reason="groq_tpm_exceeded",
                        estimated_input_tokens=prompt_tokens,
                        requested_output_tokens=max_output_tokens,
                        total_tokens_needed=needed,
                        context_window=dep.context_window,
                        health_ok=None,
                        no_proxy_ok=True,
                    )
            else:
                st = self.openrouter_limiter.stats()
                if st["rpd_used"] >= st["rpd_limit"]:
                    return PreCallCheckResult(
                        deployment=deployment_name,
                        passed=False,
                        reason="rpd_exceeded",
                        estimated_input_tokens=prompt_tokens,
                        requested_output_tokens=max_output_tokens,
                        total_tokens_needed=needed,
                        context_window=dep.context_window,
                        health_ok=None,
                        no_proxy_ok=True,
                    )
                if st["rpm_used"] >= st["rpm_limit"]:
                    return PreCallCheckResult(
                        deployment=deployment_name,
                        passed=False,
                        reason="rpm_exceeded",
                        estimated_input_tokens=prompt_tokens,
                        requested_output_tokens=max_output_tokens,
                        total_tokens_needed=needed,
                        context_window=dep.context_window,
                        health_ok=None,
                        no_proxy_ok=True,
                    )

        return PreCallCheckResult(
            deployment=deployment_name,
            passed=True,
            reason="ok",
            estimated_input_tokens=prompt_tokens,
            requested_output_tokens=max_output_tokens,
            total_tokens_needed=needed,
            context_window=dep.context_window,
            health_ok=health_ok,
            no_proxy_ok=no_proxy_ok,
        )

    def _build_candidate_order(self, preferred: str | None = None) -> list[str]:
        base = list(self.deployments.keys())
        if preferred and preferred in self.deployments:
            ordered = [preferred]
            for fb in self.context_window_fallbacks.get(preferred, []):
                if fb in self.deployments and fb not in ordered:
                    ordered.append(fb)
            for name in base:
                if name not in ordered:
                    ordered.append(name)
            return ordered
        ordered = []
        for name in base:
            if name not in ordered:
                ordered.append(name)
            for fb in self.context_window_fallbacks.get(name, []):
                if fb in self.deployments and fb not in ordered:
                    ordered.append(fb)
        return ordered

    def route_request(
        self,
        prompt: str = "",
        *,
        prompt_tokens: int | None = None,
        max_output_tokens: int = 1024,
        preferred_deployment: str | None = None,
        require_no_proxy: bool = False,
        claim_slot: bool = False,
        privacy_tag: str = "green",
    ) -> RouteDecision:
        tok_in = _estimate_tokens_fast(prompt) if prompt_tokens is None else max(0, int(prompt_tokens))
        candidates = self._build_candidate_order(preferred_deployment)
        checks: list[PreCallCheckResult] = []
        context_fallback = False
        first_fail_reason = "no_available_deployment"

        for idx, name in enumerate(candidates):
            dep = self.deployments[name]
            tracker = self.trackers[name]

            if not tracker.allow_call(claim_probe=False):
                if idx == 0:
                    first_fail_reason = f"{name}_circuit_open"
                checks.append(
                    PreCallCheckResult(
                        deployment=name,
                        passed=False,
                        reason="circuit_open",
                        estimated_input_tokens=tok_in,
                        requested_output_tokens=max_output_tokens,
                        total_tokens_needed=tok_in + max(0, int(max_output_tokens)),
                        context_window=dep.context_window,
                        health_ok=None,
                        no_proxy_ok=True,
                    )
                )
                continue

            if self.enable_pre_call_checks:
                chk = self.pre_call_check(
                    name,
                    prompt_tokens=tok_in,
                    max_output_tokens=max_output_tokens,
                    check_health=dep.is_local,
                    require_no_proxy=require_no_proxy,
                    prompt=prompt,
                    privacy_tag=privacy_tag,
                )
                checks.append(chk)
                if not chk.passed:
                    if chk.reason == "context_window_exceeded" and name in self.context_window_fallbacks:
                        context_fallback = True
                    if idx == 0:
                        first_fail_reason = f"{name}_{chk.reason}"
                    continue

            if claim_slot and not dep.is_local:
                kind = self._deployment_kind(dep)
                if kind == "groq":
                    acq = self.groq_limiter.acquire(estimated_tokens=tok_in + max(0, int(max_output_tokens)))
                elif kind == "openrouter":
                    acq = self.openrouter_limiter.acquire()
                else:
                    acq = RateLimitDecision(allowed=True, reason="ok", rpm_used=0, rpd_used=0, retry_after_sec=0.0)
                if not acq.allowed:
                    if idx == 0:
                        first_fail_reason = acq.reason
                    checks.append(
                        PreCallCheckResult(
                            deployment=name,
                            passed=False,
                            reason=acq.reason,
                            estimated_input_tokens=tok_in,
                            requested_output_tokens=max_output_tokens,
                            total_tokens_needed=tok_in + max(0, int(max_output_tokens)),
                            context_window=dep.context_window,
                            health_ok=None,
                            no_proxy_ok=True,
                        )
                    )
                    continue

            if claim_slot and not tracker.allow_call(claim_probe=True):
                if idx == 0:
                    first_fail_reason = f"{name}_circuit_open"
                checks.append(
                    PreCallCheckResult(
                        deployment=name,
                        passed=False,
                        reason="circuit_open",
                        estimated_input_tokens=tok_in,
                        requested_output_tokens=max_output_tokens,
                        total_tokens_needed=tok_in + max(0, int(max_output_tokens)),
                        context_window=dep.context_window,
                        health_ok=None,
                        no_proxy_ok=True,
                    )
                )
                continue

            reason = "primary_local" if idx == 0 and dep.is_local else (
                "context_window_fallback" if context_fallback else ("primary" if idx == 0 else f"fallback_after_{first_fail_reason}")
            )
            snapshot = {k: t.state for k, t in self.trackers.items()}
            return RouteDecision(
                selected=name,
                model=dep.model,
                base_url=dep.base_url,
                reason=reason,
                cost_usd=0.0,
                fallback_chain=tuple(candidates),
                pre_call_checks=tuple(checks),
                context_fallback_triggered=context_fallback,
                circuit_state_snapshot=snapshot,
            )

        snapshot = {k: t.state for k, t in self.trackers.items()}
        return RouteDecision(
            selected=None,
            model=None,
            base_url=None,
            reason=f"all_deployments_unavailable:{first_fail_reason}",
            cost_usd=0.0,
            fallback_chain=tuple(candidates),
            pre_call_checks=tuple(checks),
            context_fallback_triggered=context_fallback,
            circuit_state_snapshot=snapshot,
        )

    def execute(
        self,
        prompt: str,
        *,
        callables: Mapping[str, Callable[[str], Any]],
        prompt_tokens: int | None = None,
        max_output_tokens: int = 1024,
        preferred_deployment: str | None = None,
        require_no_proxy: bool = False,
        privacy_tag: str = "green",
    ) -> dict[str, Any]:
        """Execute prompt across local-first fallback chain with circuit tracking & $0.00 guard."""
        tok_in = _estimate_tokens_fast(prompt) if prompt_tokens is None else max(0, int(prompt_tokens))
        candidates = self._build_candidate_order(preferred_deployment)
        attempts: list[dict[str, Any]] = []
        context_fallback = False

        for name in candidates:
            dep = self.deployments[name]
            tracker = self.trackers[name]
            fn = callables.get(name)
            if fn is None:
                attempts.append({"deployment": name, "skipped": "no_callable"})
                continue

            if not tracker.allow_call(claim_probe=False):
                attempts.append({"deployment": name, "skipped": "circuit_open"})
                continue

            if self.enable_pre_call_checks:
                chk = self.pre_call_check(
                    name,
                    prompt_tokens=tok_in,
                    max_output_tokens=max_output_tokens,
                    check_health=dep.is_local,
                    require_no_proxy=require_no_proxy,
                    prompt=prompt,
                    privacy_tag=privacy_tag,
                )
                if not chk.passed:
                    if chk.reason == "context_window_exceeded" and name in self.context_window_fallbacks:
                        context_fallback = True
                    if chk.reason == "local_health_failed" and tracker.state == "HALF_OPEN":
                        tracker.record_failure(error_kind="health_failed", detail="local_health_failed")
                    attempts.append({"deployment": name, "skipped": chk.reason})
                    continue

            dep_kind = self._deployment_kind(dep)
            if not dep.is_local:
                if dep_kind == "groq":
                    acq = self.groq_limiter.acquire(estimated_tokens=tok_in + max(0, int(max_output_tokens)))
                elif dep_kind == "openrouter":
                    acq = self.openrouter_limiter.acquire()
                else:
                    acq = RateLimitDecision(allowed=True, reason="ok", rpm_used=0, rpd_used=0, retry_after_sec=0.0)
                if not acq.allowed:
                    attempts.append({"deployment": name, "skipped": acq.reason})
                    continue

            if not tracker.allow_call(claim_probe=True):
                attempts.append({"deployment": name, "skipped": "circuit_open"})
                continue

            try:
                result = fn(prompt)
            except Exception as exc:
                kind = _classify_error_kind(exc)
                new_state = tracker.record_failure(error_kind=kind, detail=str(exc))
                if dep_kind == "groq":
                    self.groq_limiter.record_outcome(ok=False)
                elif dep_kind == "openrouter":
                    self.openrouter_limiter.record_outcome(ok=False)
                if kind == "context_window" and name in self.context_window_fallbacks:
                    context_fallback = True
                attempts.append(
                    {
                        "deployment": name,
                        "ok": False,
                        "error_kind": kind,
                        "error": f"{type(exc).__name__}: {exc}",
                        "circuit_state": new_state,
                    }
                )
                continue

            tracker.record_success()
            if dep_kind == "groq":
                self.groq_limiter.record_outcome(ok=True)
            elif dep_kind == "openrouter":
                self.openrouter_limiter.record_outcome(ok=True)
            entry = {
                "ok": True,
                "deployment": name,
                "model": dep.model,
                "base_url": dep.base_url,
                "cost_usd": 0.0,
                "context_fallback_triggered": context_fallback,
                "attempts": attempts,
                "result": result,
            }
            with self._lock:
                self._route_log.append(
                    {
                        "ts": self._now(),
                        "ok": True,
                        "deployment": name,
                        "context_fallback": context_fallback,
                        "attempts": len(attempts) + 1,
                    }
                )
            return entry

        with self._lock:
            self._route_log.append({"ts": self._now(), "ok": False, "deployment": None, "attempts": len(attempts)})
        return {
            "ok": False,
            "deployment": None,
            "model": None,
            "cost_usd": 0.0,
            "context_fallback_triggered": context_fallback,
            "attempts": attempts,
            "error": "all_deployments_failed_or_unavailable",
        }

    def reset_deployment(self, name: str) -> None:
        self.trackers[name].reset()

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "router_version": "5.0.0",
            "cost_cap_usd": 0.0,
            "enable_pre_call_checks": self.enable_pre_call_checks,
            "no_proxy_ok": self._no_proxy_ok(),
            "context_window_fallbacks": {k: list(v) for k, v in self.context_window_fallbacks.items()},
            "deployments": {
                name: {
                    "model": dep.model,
                    "base_url": dep.base_url,
                    "is_local": dep.is_local,
                    "context_window": dep.context_window,
                    "circuit": self.trackers[name].snapshot(),
                }
                for name, dep in self.deployments.items()
            },
            "openrouter_limiter": self.openrouter_limiter.stats(),
            "groq_limiter": self.groq_limiter.stats(),
        }
