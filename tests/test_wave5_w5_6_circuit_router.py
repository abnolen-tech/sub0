"""Behavioral tests for Wave 5 Phase W5-6: LocalFirstRouterV5 (Epics 31-36)."""

from __future__ import annotations

import ast
import concurrent.futures
from pathlib import Path

import pytest

from sub0.rate_limiter import (
    CooldownTracker,
    DeploymentEndpoint,
    LocalFirstRouterV5,
    OPENROUTER_FREE_MODEL_ID,
    OPENROUTER_FREE_RPM,
    OPENROUTER_FREE_RPD,
    OpenRouterFreeRateLimiter,
    QWEN4_DEFAULT_BASE_URL,
    QWEN4_DEFAULT_CONTEXT_WINDOW,
    QWEN4_MODEL_ID,
    default_openrouter_free_endpoint,
    default_qwen4_endpoint,
    ensure_loopback_no_proxy,
)


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_rate_limiter_has_zero_litellm_imports() -> None:
    src_path = Path(__file__).resolve().parents[1] / "src" / "sub0" / "rate_limiter.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "litellm" not in imported


def test_ensure_loopback_no_proxy_merges_without_duplicates() -> None:
    env: dict[str, str] = {"NO_PROXY": "internal.lan,localhost"}
    merged = ensure_loopback_no_proxy(env)
    parts = [p.strip() for p in merged.split(",")]
    assert "127.0.0.1" in parts
    assert "localhost" in parts
    assert parts.count("localhost") == 1
    assert "internal.lan" in parts


def test_deployment_endpoint_rejects_paid_cost_and_models() -> None:
    with pytest.raises(ValueError, match="\\$0.00"):
        DeploymentEndpoint(
            name="paid_ep",
            model="openrouter/test:free",
            base_url="https://openrouter.ai/api/v1",
            context_window=8192,
            cost_per_call_usd=0.01,
        )
    with pytest.raises(ValueError, match="paid model"):
        DeploymentEndpoint(
            name="gpt_ep",
            model="openai/gpt-4o",
            base_url="https://api.openai.com/v1",
            context_window=8192,
        )
    with pytest.raises(ValueError, match="verified ':free'"):
        DeploymentEndpoint(
            name="unverified_or",
            model="openrouter/meta-llama/llama-3.3-70b-instruct",
            base_url="https://openrouter.ai/api/v1",
            context_window=8192,
        )


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://0.0.0.0:8080/v1",
        "http://192.168.1.50:8080/v1",
        "https://example.com/v1",
        "ftp://127.0.0.1:8080/v1",
    ],
)
def test_local_deployment_rejects_non_loopback_urls(bad_url: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        DeploymentEndpoint(
            name="local_bad",
            model=QWEN4_MODEL_ID,
            base_url=bad_url,
            context_window=32768,
            is_local=True,
        )


def test_default_endpoints_match_wave5_spec() -> None:
    q = default_qwen4_endpoint()
    o = default_openrouter_free_endpoint()
    assert q.model == "Qwen4-35B-A3B"
    assert q.base_url == QWEN4_DEFAULT_BASE_URL
    assert q.is_local is True
    assert q.context_window == QWEN4_DEFAULT_CONTEXT_WINDOW
    assert o.model == OPENROUTER_FREE_MODEL_ID
    assert o.is_local is False
    assert o.context_window > q.context_window


def test_cooldown_tracker_closed_open_half_open_recovery() -> None:
    clock = _FakeClock()
    tr = CooldownTracker(allowed_fails=3, cooldown_time=30.0, now_fn=clock.now)
    assert tr.state == "CLOSED"
    assert tr.record_failure(error_kind="timeout") == "CLOSED"
    assert tr.record_failure(error_kind="timeout") == "CLOSED"
    assert tr.record_failure(error_kind="connection") == "OPEN"
    assert tr.allow_call(claim_probe=True) is False
    assert tr.remaining_cooldown_sec() == 30.0

    clock.advance(15.0)
    assert tr.state == "OPEN"
    assert tr.remaining_cooldown_sec() == 15.0

    clock.advance(15.0)
    assert tr.state == "HALF_OPEN"
    assert tr.allow_call(claim_probe=True) is True
    assert tr.allow_call(claim_probe=True) is False  # single probe guard

    tr.record_success()
    assert tr.state == "CLOSED"
    snap = tr.snapshot()
    assert snap["total_successes"] == 1
    assert snap["total_fails"] == 3
    assert snap["error_counts"] == {"timeout": 2, "connection": 1}


def test_cooldown_tracker_half_open_failure_reopens() -> None:
    clock = _FakeClock()
    tr = CooldownTracker(allowed_fails=1, cooldown_time=10.0, now_fn=clock.now)
    assert tr.record_failure(error_kind="timeout") == "OPEN"
    clock.advance(10.0)
    assert tr.state == "HALF_OPEN"
    assert tr.allow_call(claim_probe=True) is True
    assert tr.record_failure(error_kind="timeout") == "OPEN"
    assert tr.allow_call(claim_probe=True) is False


def test_router_prefers_local_qwen4_when_healthy() -> None:
    router = LocalFirstRouterV5(
        qwen4_health_fn=lambda: True,
        env={"NO_PROXY": "127.0.0.1,localhost"},
    )
    decision = router.route_request("Explain CAN frames", max_output_tokens=512, require_no_proxy=True)
    assert decision.selected == "local_qwen4"
    assert decision.model == QWEN4_MODEL_ID
    assert decision.base_url == QWEN4_DEFAULT_BASE_URL
    assert decision.cost_usd == 0.0
    assert decision.reason == "primary_local"
    assert decision.context_fallback_triggered is False


def test_router_pre_call_check_blocks_missing_no_proxy_and_falls_back() -> None:
    router = LocalFirstRouterV5(qwen4_health_fn=lambda: True, env={})
    chk = router.pre_call_check("local_qwen4", prompt_tokens=100, require_no_proxy=True)
    assert chk.passed is False
    assert chk.reason == "missing_loopback_no_proxy"
    decision = router.route_request(prompt_tokens=100, require_no_proxy=True)
    assert decision.selected == "openrouter_free"
    assert decision.cost_usd == 0.0


def test_router_context_window_fallback_triggers_openrouter() -> None:
    router = LocalFirstRouterV5(
        qwen4_health_fn=lambda: True,
        env={"NO_PROXY": "127.0.0.1,localhost"},
    )
    decision = router.route_request(prompt_tokens=40000, max_output_tokens=2048)
    assert decision.selected == "openrouter_free"
    assert decision.context_fallback_triggered is True
    assert decision.reason == "context_window_fallback"
    assert decision.pre_call_checks[0].reason == "context_window_exceeded"


def test_router_fails_over_when_local_health_down() -> None:
    router = LocalFirstRouterV5(qwen4_health_fn=lambda: False)
    decision = router.route_request("Hello", max_output_tokens=256)
    assert decision.selected == "openrouter_free"
    assert decision.pre_call_checks[0].reason == "local_health_failed"
    assert decision.cost_usd == 0.0


def test_router_execute_trips_qwen4_circuit_and_recovers_after_cooldown() -> None:
    clock = _FakeClock()
    router = LocalFirstRouterV5(
        allowed_fails=2,
        cooldown_time=20.0,
        qwen4_health_fn=lambda: True,
        now_fn=clock.now,
        openrouter_limiter=OpenRouterFreeRateLimiter(now_fn=clock.now),
    )

    def failing_local(_p: str) -> str:
        raise TimeoutError("llama-server timed out")

    def ok_cloud(p: str) -> str:
        return f"cloud:{p}"

    r1 = router.execute("p1", callables={"local_qwen4": failing_local, "openrouter_free": ok_cloud})
    assert r1["ok"] is True and r1["deployment"] == "openrouter_free"
    assert router.trackers["local_qwen4"].state == "CLOSED"

    r2 = router.execute("p2", callables={"local_qwen4": failing_local, "openrouter_free": ok_cloud})
    assert r2["ok"] is True and r2["deployment"] == "openrouter_free"
    assert router.trackers["local_qwen4"].state == "OPEN"

    local_calls = 0

    def healthy_local(p: str) -> str:
        nonlocal local_calls
        local_calls += 1
        return f"local:{p}"

    # While OPEN, local callable must NOT be invoked.
    r3 = router.execute("p3", callables={"local_qwen4": healthy_local, "openrouter_free": ok_cloud})
    assert r3["deployment"] == "openrouter_free"
    assert local_calls == 0

    # After cooldown expires, HALF_OPEN probe runs and restores CLOSED.
    clock.advance(21.0)
    r4 = router.execute("p4", callables={"local_qwen4": healthy_local, "openrouter_free": ok_cloud})
    assert r4["deployment"] == "local_qwen4"
    assert r4["result"] == "local:p4"
    assert local_calls == 1
    assert router.trackers["local_qwen4"].state == "CLOSED"


def test_router_execute_runtime_context_error_triggers_context_fallback() -> None:
    router = LocalFirstRouterV5(qwen4_health_fn=lambda: True)

    def ctx_fail(_p: str) -> str:
        raise RuntimeError("context length exceeded 32768 tokens")

    res = router.execute(
        "huge prompt",
        callables={"local_qwen4": ctx_fail, "openrouter_free": lambda _p: "recovered"},
    )
    assert res["ok"] is True
    assert res["deployment"] == "openrouter_free"
    assert res["context_fallback_triggered"] is True
    assert res["attempts"][0]["error_kind"] == "context_window"


def test_openrouter_failed_calls_count_against_rpm_and_rpd() -> None:
    clock = _FakeClock()
    limiter = OpenRouterFreeRateLimiter(rpm_limit=OPENROUTER_FREE_RPM, rpd_limit=OPENROUTER_FREE_RPD, now_fn=clock.now)
    router = LocalFirstRouterV5(
        allowed_fails=99,
        qwen4_health_fn=lambda: False,
        openrouter_limiter=limiter,
        now_fn=clock.now,
    )

    def boom(_p: str) -> str:
        raise RuntimeError("503 upstream error")

    for i in range(OPENROUTER_FREE_RPM):
        res = router.execute(f"q{i}", callables={"openrouter_free": boom})
        assert res["ok"] is False

    stats = limiter.stats()
    assert stats["rpm_used"] == OPENROUTER_FREE_RPM
    assert stats["failed_calls"] == OPENROUTER_FREE_RPM

    # Next request must be blocked by RPM even though previous calls failed.
    res_blocked = router.execute("blocked", callables={"openrouter_free": lambda _p: "ok"})
    assert res_blocked["ok"] is False
    assert any(a.get("skipped") == "rpm_exceeded" for a in res_blocked["attempts"])

    # Advance past minute window until RPD is exhausted.
    clock.advance(61.0)
    for i in range(OPENROUTER_FREE_RPM):
        router.execute(f"m2_{i}", callables={"openrouter_free": boom})
    clock.advance(61.0)
    for i in range(OPENROUTER_FREE_RPD - (2 * OPENROUTER_FREE_RPM)):
        router.execute(f"m3_{i}", callables={"openrouter_free": boom})

    rpd_blocked = router.execute("rpd_blocked", callables={"openrouter_free": lambda _p: "ok"})
    assert rpd_blocked["ok"] is False
    assert limiter.stats()["rpd_used"] == OPENROUTER_FREE_RPD
    assert any(a.get("skipped") == "rpd_exceeded" for a in rpd_blocked["attempts"])


def test_router_disable_pre_call_checks_skips_health_probe() -> None:
    probed = False

    def spy_health() -> bool:
        nonlocal probed
        probed = True
        return False

    router = LocalFirstRouterV5(enable_pre_call_checks=False, qwen4_health_fn=spy_health)
    res = router.execute("hi", callables={"local_qwen4": lambda _p: "ok"})
    assert res["ok"] is True
    assert res["deployment"] == "local_qwen4"
    assert probed is False


def test_router_concurrent_execution_is_thread_safe() -> None:
    router = LocalFirstRouterV5(qwen4_health_fn=lambda: True)

    def worker(idx: int) -> dict:
        return router.execute(
            f"msg-{idx}",
            callables={"local_qwen4": lambda p: f"ok:{p}", "openrouter_free": lambda p: f"fb:{p}"},
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(40)))

    assert len(results) == 40
    assert all(r["ok"] and r["deployment"] == "local_qwen4" and r["cost_usd"] == 0.0 for r in results)
    snap = router.status_snapshot()
    assert snap["deployments"]["local_qwen4"]["circuit"]["total_successes"] == 40


def test_router_all_offline_returns_fail_closed() -> None:
    router = LocalFirstRouterV5(qwen4_health_fn=lambda: False)
    res = router.execute("hi", callables={"local_qwen4": lambda _p: "nope"})
    assert res["ok"] is False
    assert res["deployment"] is None
    assert res["cost_usd"] == 0.0


def test_router_duplicate_deployment_rejected() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        LocalFirstRouterV5(deployments=[default_qwen4_endpoint(), default_qwen4_endpoint()])


def test_router_max_output_tokens_check() -> None:
    router = LocalFirstRouterV5(qwen4_health_fn=lambda: True)
    chk = router.pre_call_check("local_qwen4", prompt_tokens=100, max_output_tokens=99999)
    assert chk.passed is False
    assert chk.reason in {"context_window_exceeded", "max_output_tokens_exceeded"}
    chk2 = router.pre_call_check("local_qwen4", prompt_tokens=100, max_output_tokens=5000)
    assert chk2.passed is False
    assert chk2.reason == "max_output_tokens_exceeded"


def test_router_status_snapshot_and_reset() -> None:
    clock = _FakeClock()
    router = LocalFirstRouterV5(allowed_fails=1, cooldown_time=60.0, qwen4_health_fn=lambda: True, now_fn=clock.now)
    router.trackers["local_qwen4"].record_failure(error_kind="timeout")
    assert router.status_snapshot()["deployments"]["local_qwen4"]["circuit"]["state"] == "OPEN"
    router.reset_deployment("local_qwen4")
    assert router.status_snapshot()["deployments"]["local_qwen4"]["circuit"]["state"] == "CLOSED"
    assert router.status_snapshot()["router_version"] == "5.0.0"


@pytest.mark.parametrize(
    "preferred",
    ["local_qwen4", "openrouter_free", None],
)
def test_router_preferred_deployment_ordering(preferred: str | None) -> None:
    router = LocalFirstRouterV5(
        qwen4_health_fn=lambda: True,
        env={"NO_PROXY": "127.0.0.1,localhost"},
    )
    dec = router.route_request("short prompt", preferred_deployment=preferred, max_output_tokens=256)
    expected = preferred or "local_qwen4"
    assert dec.selected == expected
    assert dec.cost_usd == 0.0
    assert dec.fallback_chain[0] == expected


@pytest.mark.parametrize(
    ("missing_key", "expected_selected"),
    [
        ("local_qwen4", "openrouter_free"),
        ("openrouter_free", "local_qwen4"),
    ],
)
def test_router_execute_skips_missing_callable(missing_key: str, expected_selected: str) -> None:
    router = LocalFirstRouterV5(qwen4_health_fn=lambda: True)
    callables = {expected_selected: lambda p: f"{expected_selected}:{p}"}
    res = router.execute("hello", callables=callables)
    assert res["ok"] is True
    assert res["deployment"] == expected_selected
    if missing_key == "local_qwen4":
        assert any(a.get("skipped") == "no_callable" for a in res["attempts"])


@pytest.mark.parametrize(
    "health_url",
    [
        "http://0.0.0.0:8080/health",
        "http://192.168.1.9:8080/health",
        "https://external.example/health",
    ],
)
def test_local_deployment_rejects_non_loopback_health_url(health_url: str) -> None:
    with pytest.raises(ValueError, match="health_url must be loopback"):
        DeploymentEndpoint(
            name="bad_health",
            model=QWEN4_MODEL_ID,
            base_url=QWEN4_DEFAULT_BASE_URL,
            health_url=health_url,
            context_window=32768,
            is_local=True,
        )


@pytest.mark.parametrize(
    "bad_name",
    ["", "   "],
)
def test_deployment_rejects_blank_name(bad_name: str) -> None:
    with pytest.raises(ValueError, match="cannot be empty"):
        DeploymentEndpoint(
            name=bad_name,
            model=QWEN4_MODEL_ID,
            base_url=QWEN4_DEFAULT_BASE_URL,
            context_window=32768,
            is_local=True,
        )


@pytest.mark.parametrize(
    ("ctx", "out"),
    [(0, 128), (-10, 128), (1024, 0), (1024, -1)],
)
def test_deployment_rejects_nonpositive_token_limits(ctx: int, out: int) -> None:
    with pytest.raises(ValueError, match="positive integers"):
        DeploymentEndpoint(
            name="bad_tok",
            model=QWEN4_MODEL_ID,
            base_url=QWEN4_DEFAULT_BASE_URL,
            context_window=ctx,
            max_output_tokens=out,
            is_local=True,
        )


def test_deployment_rejects_negative_cooldown() -> None:
    with pytest.raises(ValueError, match="cooldown_time"):
        DeploymentEndpoint(
            name="bad_cd",
            model=QWEN4_MODEL_ID,
            base_url=QWEN4_DEFAULT_BASE_URL,
            context_window=32768,
            is_local=True,
            cooldown_time=-1.0,
        )


def test_router_custom_context_window_fallback_chain() -> None:
    ep_small = DeploymentEndpoint(
        name="small_local",
        model=QWEN4_MODEL_ID,
        base_url=QWEN4_DEFAULT_BASE_URL,
        context_window=2048,
        max_output_tokens=512,
        is_local=True,
        priority=0,
    )
    ep_large = DeploymentEndpoint(
        name="large_free",
        model=OPENROUTER_FREE_MODEL_ID,
        base_url="https://openrouter.ai/api/v1",
        context_window=65536,
        max_output_tokens=2048,
        is_local=False,
        priority=10,
    )
    router = LocalFirstRouterV5(
        deployments=[ep_small, ep_large],
        context_window_fallbacks={"small_local": ["large_free"]},
        qwen4_health_fn=lambda: True,
    )
    dec = router.route_request(prompt_tokens=3000, max_output_tokens=512)
    assert dec.selected == "large_free"
    assert dec.context_fallback_triggered is True
    assert dec.reason == "context_window_fallback"
