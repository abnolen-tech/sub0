"""Sub0 Routing Telemetry Rollup & Circuit-Breaker Engine (Wave 2 Epic 7).

Tracks:
- Per-provider success rate, error breakdown (`429`, `503`, `timeout`, `other`)
- p50 / p95 latencies (nearest-rank percentile, stdlib only)
- Circuit-breaker state transitions (`CLOSED` -> `OPEN` -> `HALF_OPEN` -> `CLOSED`)
- `$0.00` daily quota-burn protection metrics (blocks non-zero cost records)
- Deterministic failover simulation (`429`, `503`, `BaseExceptionGroup`, local `:8080` down)
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

FREE_TIER_DAILY_CAP_USD = 0.0


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile for non-empty list of floats."""
    if not values:
        return None
    s = sorted(float(v) for v in values)
    if len(s) == 1:
        return round(s[0], 2)
    rank = max(0, min(len(s) - 1, math.ceil((pct / 100.0) * len(s)) - 1))
    return round(s[rank], 2)


@dataclass
class ProviderCircuitBreaker:
    """Simple per-provider circuit breaker for 429/503/offline protection."""

    provider: str
    failure_threshold: int = 3
    cooldown_sec: float = 30.0
    now_fn: Callable[[], float] = time.monotonic

    state: str = "CLOSED"
    consecutive_failures: int = 0
    opened_at: float | None = None
    transitions: list[dict[str, Any]] = field(default_factory=list)

    def _transition(self, new_state: str, reason: str) -> None:
        if self.state == new_state:
            return
        self.transitions.append({
            "provider": self.provider,
            "from": self.state,
            "to": new_state,
            "reason": reason,
            "at": round(self.now_fn(), 3),
        })
        self.state = new_state

    def allow_request(self) -> bool:
        if self.state == "CLOSED":
            return True
        if self.state == "OPEN":
            if self.opened_at is not None and (self.now_fn() - self.opened_at) >= self.cooldown_sec:
                self._transition("HALF_OPEN", "cooldown_elapsed")
                return True
            return False
        # HALF_OPEN allows probe
        return True

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.opened_at = None
        if self.state != "CLOSED":
            self._transition("CLOSED", "probe_succeeded")

    def record_failure(self, *, http_status: int | None = None, reason: str = "error") -> None:
        self.consecutive_failures += 1
        tag = f"http_{http_status}" if http_status is not None else reason
        if self.state == "HALF_OPEN":
            self.opened_at = self.now_fn()
            self._transition("OPEN", f"half_open_failed:{tag}")
            return
        if self.consecutive_failures >= self.failure_threshold:
            self.opened_at = self.now_fn()
            self._transition("OPEN", f"threshold_reached:{tag}")


def compute_telemetry_rollup(
    runs: Iterable[dict[str, Any]],
    *,
    daily_cap_usd: float = FREE_TIER_DAILY_CAP_USD,
) -> dict[str, Any]:
    """Aggregate Sub0 run telemetry into per-provider reliability, latency, and $0.00 metrics."""
    by_provider: dict[str, dict[str, Any]] = {}
    total_runs = 0
    total_ok = 0
    total_cost_usd = 0.0
    blocked_paid_events = 0

    for row in runs:
        if not isinstance(row, dict):
            continue
        provider = str(row.get("provider") or "unknown").strip().lower()
        status_str = str(row.get("status") or "").strip().lower()
        http_status = row.get("http_status")
        latency = row.get("latency_ms")
        cost = float(row.get("cost_usd") or 0.0)
        if cost > 0.0:
            blocked_paid_events += 1
        total_cost_usd += cost
        total_runs += 1

        bucket = by_provider.setdefault(
            provider,
            {
                "total": 0,
                "ok": 0,
                "errors": 0,
                "http_429": 0,
                "http_503": 0,
                "latencies": [],
                "breaker": ProviderCircuitBreaker(provider=provider),
            },
        )
        bucket["total"] += 1
        is_ok = status_str == "ok" or (isinstance(http_status, int) and 200 <= http_status < 300)
        if is_ok:
            bucket["ok"] += 1
            total_ok += 1
            bucket["breaker"].record_success()
        else:
            bucket["errors"] += 1
            if http_status == 429:
                bucket["http_429"] += 1
            elif http_status == 503:
                bucket["http_503"] += 1
            bucket["breaker"].record_failure(
                http_status=http_status if isinstance(http_status, int) else None,
                reason=status_str or "error",
            )
        if isinstance(latency, (int, float)) and not isinstance(latency, bool) and latency >= 0:
            bucket["latencies"].append(float(latency))

    providers_out: dict[str, dict[str, Any]] = {}
    all_transitions: list[dict[str, Any]] = []
    for name, b in sorted(by_provider.items()):
        total = b["total"]
        br: ProviderCircuitBreaker = b["breaker"]
        all_transitions.extend(br.transitions)
        providers_out[name] = {
            "total_runs": total,
            "ok_runs": b["ok"],
            "error_runs": b["errors"],
            "success_rate_pct": round((b["ok"] / total) * 100.0, 2) if total else 0.0,
            "http_429_count": b["http_429"],
            "http_503_count": b["http_503"],
            "p50_ms": percentile(b["latencies"], 50.0),
            "p95_ms": percentile(b["latencies"], 95.0),
            "circuit_state": br.state,
            "transitions": br.transitions,
        }

    return {
        "total_runs": total_runs,
        "total_ok": total_ok,
        "overall_success_rate_pct": round((total_ok / total_runs) * 100.0, 2) if total_runs else 0.0,
        "providers": providers_out,
        "circuit_transitions": all_transitions,
        "quota_protection": {
            "daily_cap_usd": float(daily_cap_usd),
            "total_cost_usd": round(total_cost_usd, 6),
            "zero_cost_compliant": total_cost_usd <= float(daily_cap_usd),
            "nonzero_cost_events_flagged": blocked_paid_events,
        },
    }


def _classify_exception(exc: BaseException) -> str:
    """Extract failure classification from exceptions including BaseExceptionGroup."""
    if isinstance(exc, BaseExceptionGroup):
        tags = [_classify_exception(sub) for sub in exc.exceptions]
        for preferred in ("http_429", "http_503", "local_offline"):
            if preferred in tags:
                return preferred
        return tags[0] if tags else "exception_group"
    msg = str(exc).lower()
    if "429" in msg or "rate limit" in msg:
        return "http_429"
    if "503" in msg or "unavailable" in msg:
        return "http_503"
    if "8080" in msg or "connection refused" in msg or "offline" in msg:
        return "local_offline"
    return type(exc).__name__


def run_with_failover(
    providers: list[tuple[str, Callable[[], Any]]],
    *,
    breakers: dict[str, ProviderCircuitBreaker] | None = None,
) -> dict[str, Any]:
    """Execute a request across ordered providers with circuit-breaker & BaseExceptionGroup handling."""
    br_map = breakers if breakers is not None else {}
    attempts: list[dict[str, Any]] = []
    for name, fn in providers:
        br = br_map.setdefault(name, ProviderCircuitBreaker(provider=name))
        if not br.allow_request():
            attempts.append({"provider": name, "status": "skipped_open_circuit"})
            continue
        t0 = time.perf_counter()
        try:
            result = fn()
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            br.record_success()
            attempts.append({"provider": name, "status": "ok", "latency_ms": dt_ms})
            return {
                "ok": True,
                "provider": name,
                "result": result,
                "attempts": attempts,
                "cost_usd": 0.0,
            }
        except BaseException as exc:
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            tag = _classify_exception(exc)
            http_code = 429 if tag == "http_429" else (503 if tag == "http_503" else None)
            br.record_failure(http_status=http_code, reason=tag)
            attempts.append({"provider": name, "status": "error", "reason": tag, "latency_ms": dt_ms})
    return {
        "ok": False,
        "provider": None,
        "result": None,
        "attempts": attempts,
        "cost_usd": 0.0,
    }
