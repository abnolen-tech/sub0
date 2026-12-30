"""Offline unit tests for Dec 2026 free-tier API cleanup (Ticket 1).

Covers:
  1. Retired GitHub Models (shut down Jul 2026) removal & fail-closed rejection
  2. Groq Dec 14, 2026 free-tier ceilings (10 RPM / 100 RPD, 8K TPM / 200K TPD)
  3. Unpaid Google AI Studio privacy-tag guard (green/non-private only) with
     local Qwen4 (127.0.0.1:8080/v1, 500ms /health probe, NO_PROXY) as primary
"""

from __future__ import annotations

import pytest

from sub0.config import (
    GROQ_FREE_RPD,
    GROQ_FREE_RPM,
    GROQ_FREE_TPD,
    GROQ_FREE_TPM,
    UntrustedProviderError,
    is_retired_provider,
    validate_model,
)
from sub0.privacy import enforce_google_ai_studio_privacy, is_green_privacy_tag
from sub0.rate_limiter import (
    QWEN4_DEFAULT_BASE_URL,
    QWEN4_DEFAULT_HEALTH_URL,
    QWEN4_HEALTH_TIMEOUT_SEC,
    DeploymentEndpoint,
    GroqFreeRateLimiter,
    LocalFirstRouterV5,
    default_google_ai_studio_free_endpoint,
    default_groq_free_endpoint,
    default_openrouter_free_endpoint,
    default_qwen4_endpoint,
    ensure_loopback_no_proxy,
)
from sub0.verify import audit_zero_cost_architecture_drift, build_privacy_tagged_routing_table

# ---------------------------------------------------------------------------
# 1. Retired GitHub Models (Jul 2026) fail-closed removal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_id",
    [
        "github_models",
        "github-models",
        "github/gpt-4o-mini",
        "github_models/meta-llama-3",
        "https://models.inference.ai.azure.com/chat/completions",
    ],
)
def test_retired_github_models_blocked_in_config(bad_id: str) -> None:
    assert is_retired_provider(bad_id) is True
    with pytest.raises(UntrustedProviderError, match="retired"):
        validate_model(bad_id, env={"GOOGLE_GENAI_USE_VERTEXAI": "FALSE"})


def test_retired_github_models_blocked_in_deployment_endpoint() -> None:
    with pytest.raises(ValueError, match="retired"):
        DeploymentEndpoint(
            name="github_models_free",
            model="openrouter/openrouter/free",
            base_url="https://models.inference.ai.azure.com",
            context_window=32768,
            is_local=False,
        )


def test_retired_github_models_excluded_from_routing_table_and_drift_audit() -> None:
    table = build_privacy_tagged_routing_table(
        {"github_models": True, "qwen4_local": False, "groq_fast": True},
        privacy_tag="green",
    )
    assert "github_models" not in table["candidates"]
    assert table["selected"] == "groq_fast"

    drift = audit_zero_cost_architecture_drift(
        {"router.py": 'BASE = "https://models.inference.ai.azure.com/v1"'}
    )
    assert drift["compliant"] is False
    assert any(f["rule"] == "retired_github_models" for f in drift["findings"])


# ---------------------------------------------------------------------------
# 2. Groq Dec 14, 2026 free-tier limits (10 RPM / 100 RPD, 8K TPM / 200K TPD)
# ---------------------------------------------------------------------------


def test_groq_dec2026_ceiling_constants() -> None:
    assert GROQ_FREE_RPM == 10
    assert GROQ_FREE_RPD == 100
    assert GROQ_FREE_TPM == 8_000
    assert GROQ_FREE_TPD == 200_000


def test_groq_limiter_enforces_10_rpm_and_recovers_after_60s() -> None:
    clock = [1_000.0]
    limiter = GroqFreeRateLimiter(now_fn=lambda: clock[0])

    for i in range(10):
        dec = limiter.acquire(estimated_tokens=100)
        assert dec.allowed is True, f"call {i + 1} should succeed"
        limiter.record_outcome(ok=(i % 2 == 0))

    blocked = limiter.acquire(estimated_tokens=100)
    assert blocked.allowed is False
    assert blocked.reason == "groq_rpm_exceeded"
    assert blocked.rpm_used == 10

    clock[0] += 61.0
    recovered = limiter.acquire(estimated_tokens=100)
    assert recovered.allowed is True
    assert recovered.rpm_used == 1
    assert recovered.rpd_used == 11


def test_groq_limiter_enforces_100_rpd() -> None:
    clock = [10_000.0]
    limiter = GroqFreeRateLimiter(now_fn=lambda: clock[0])

    for i in range(100):
        if i > 0 and i % 10 == 0:
            clock[0] += 61.0
        dec = limiter.acquire(estimated_tokens=50)
        assert dec.allowed is True

    clock[0] += 61.0
    blocked = limiter.acquire(estimated_tokens=50)
    assert blocked.allowed is False
    assert blocked.reason == "groq_rpd_exceeded"
    assert blocked.rpd_used == 100


def test_groq_limiter_enforces_8k_tpm_and_200k_tpd() -> None:
    clock = [5_000.0]
    limiter = GroqFreeRateLimiter(now_fn=lambda: clock[0])

    assert limiter.acquire(estimated_tokens=5_000).allowed is True
    tpm_blocked = limiter.acquire(estimated_tokens=3_500)
    assert tpm_blocked.allowed is False
    assert tpm_blocked.reason == "groq_tpm_exceeded"

    # Burn 200,000 TPD across minutes without tripping RPM/RPD/TPM
    clock2 = [20_000.0]
    tpd_limiter = GroqFreeRateLimiter(now_fn=lambda: clock2[0])
    for _ in range(25):
        assert tpd_limiter.acquire(estimated_tokens=8_000).allowed is True
        clock2[0] += 61.0
    tpd_blocked = tpd_limiter.acquire(estimated_tokens=100)
    assert tpd_blocked.allowed is False
    assert tpd_blocked.reason == "groq_tpd_exceeded"


def test_router_fails_over_from_groq_after_10_rpm() -> None:
    clock = [1_000.0]
    groq_lim = GroqFreeRateLimiter(now_fn=lambda: clock[0])
    router = LocalFirstRouterV5(
        deployments=[
            default_qwen4_endpoint(),
            default_groq_free_endpoint(),
            default_openrouter_free_endpoint(),
        ],
        context_window_fallbacks={"local_qwen4": ["groq_free", "openrouter_free"]},
        groq_limiter=groq_lim,
        qwen4_health_fn=lambda: False,
        env={"NO_PROXY": "127.0.0.1,localhost"},
    )

    for _ in range(10):
        res = router.execute(
            "summarize public release notes",
            callables={
                "local_qwen4": lambda p: "local",
                "groq_free": lambda p: "groq_ok",
                "openrouter_free": lambda p: "or_ok",
            },
            prompt_tokens=100,
            max_output_tokens=100,
            privacy_tag="green",
        )
        assert res["ok"] is True
        assert res["deployment"] == "groq_free"

    # 11th call within 60s must skip groq_free (10 RPM hit) and fail over to openrouter_free
    res11 = router.execute(
        "summarize public release notes",
        callables={
            "local_qwen4": lambda p: "local",
            "groq_free": lambda p: "groq_ok",
            "openrouter_free": lambda p: "or_ok",
        },
        prompt_tokens=100,
        max_output_tokens=100,
        privacy_tag="green",
    )
    assert res11["ok"] is True
    assert res11["deployment"] == "openrouter_free"
    assert any(
        a.get("deployment") == "groq_free" and a.get("skipped") == "groq_rpm_exceeded"
        for a in res11["attempts"]
    )


# ---------------------------------------------------------------------------
# 3. Privacy-tag guard for unpaid Google AI Studio + local Qwen4 primary
# ---------------------------------------------------------------------------


def test_google_ai_studio_privacy_guard_helpers() -> None:
    assert is_green_privacy_tag("green") is True
    assert is_green_privacy_tag("public") is True
    assert is_green_privacy_tag("private") is False
    assert is_green_privacy_tag("red") is False
    assert is_green_privacy_tag(None) is False

    ok, reason = enforce_google_ai_studio_privacy("Write a Python sort function.", privacy_tag="green")
    assert ok is True
    assert reason == "ok"

    ok_priv, reason_priv = enforce_google_ai_studio_privacy("Write a Python sort function.", privacy_tag="private")
    assert ok_priv is False
    assert "privacy_tag_not_green" in reason_priv

    ok_pii, reason_pii = enforce_google_ai_studio_privacy(
        "Check HAOS at 192.168.1.192 for me", privacy_tag="green"
    )
    assert ok_pii is False
    assert "sensitive_content_detected" in reason_pii


def test_router_keeps_local_qwen4_primary_and_blocks_private_google_ai_studio() -> None:
    env: dict[str, str] = {}
    ensure_loopback_no_proxy(env)
    assert "127.0.0.1" in env["NO_PROXY"]
    assert "localhost" in env["NO_PROXY"]
    assert QWEN4_DEFAULT_BASE_URL == "http://127.0.0.1:8080/v1"
    assert QWEN4_DEFAULT_HEALTH_URL == "http://127.0.0.1:8080/health"
    assert QWEN4_HEALTH_TIMEOUT_SEC == 0.5

    # Local Qwen4 healthy -> always selected primary even for green prompts
    router_local_up = LocalFirstRouterV5(
        deployments=[default_qwen4_endpoint(), default_google_ai_studio_free_endpoint()],
        qwen4_health_fn=lambda: True,
        env=env,
    )
    dec_primary = router_local_up.route_request(
        "Public algorithm question",
        privacy_tag="green",
        require_no_proxy=True,
    )
    assert dec_primary.selected == "local_qwen4"
    assert dec_primary.base_url == "http://127.0.0.1:8080/v1"

    # Local Qwen4 offline -> green clean prompt may use unpaid Google AI Studio
    router_local_down = LocalFirstRouterV5(
        deployments=[default_qwen4_endpoint(), default_google_ai_studio_free_endpoint()],
        qwen4_health_fn=lambda: False,
        env=env,
    )
    dec_green = router_local_down.route_request(
        "Public algorithm question",
        privacy_tag="green",
    )
    assert dec_green.selected == "google_ai_studio_free"

    # Local Qwen4 offline -> private prompt MUST NOT go to unpaid Google AI Studio
    dec_private = router_local_down.route_request(
        "Family schedule and home alarm status",
        privacy_tag="private",
    )
    assert dec_private.selected is None
    assert any(
        c.deployment == "google_ai_studio_free" and c.reason.startswith("privacy_guard_blocked:")
        for c in dec_private.pre_call_checks
    )

    # Local Qwen4 offline -> green tag with embedded private IP/email MUST be blocked
    dec_leaked = router_local_down.route_request(
        "Contact user@example.com about 192.168.1.192",
        privacy_tag="green",
    )
    assert dec_leaked.selected is None
    assert any(
        c.deployment == "google_ai_studio_free" and "sensitive_content_detected" in c.reason
        for c in dec_leaked.pre_call_checks
    )
