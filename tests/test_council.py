from __future__ import annotations

import pytest

from sub0.config import Sub0Config
from sub0.council import (
    CouncilPrivacyError,
    CouncilQuorumError,
    run_council,
)


def _cfg() -> Sub0Config:
    return Sub0Config(qwen4_model="openai/qwen4-7900xtx", include_qwen4=True)


def test_council_highlights_disagreements_and_handles_429_quorum() -> None:
    def fake_caller(model: str, _prompt: str) -> str:
        if model.startswith("groq/"):
            raise RuntimeError("HTTP 429 rate limit exceeded")
        if model == "openai/qwen4-7900xtx":
            return (
                "- Division by zero risk in ratio calculation\n"
                "- Missing boolean check on integer status code"
            )
        return (
            "- Division by zero risk in ratio calculation\n"
            "- Proxy environment variables hijack loopback health probe"
        )

    res = run_council("Review sample code", _cfg(), caller_fn=fake_caller)
    assert res.degraded is True
    assert len(res.responders) == 2
    assert any("rate_limited" in f for f in res.failed_or_rate_limited)
    assert any("Division by zero" in c for c in res.consensus)
    assert any("Proxy environment" in d for d in res.disagreements)
    md = res.format_markdown()
    assert "### Disagreements" in md


def test_council_blocks_sensitive_payload_before_cloud_fanout() -> None:
    called = False

    def spy_caller(_model: str, _prompt: str) -> str:
        nonlocal called
        called = True
        return "should not run"

    with pytest.raises(CouncilPrivacyError):
        run_council("token=AIzaSyFakeSecretValue1234567890", _cfg(), caller_fn=spy_caller)
    assert called is False


def test_council_fails_when_quorum_not_met() -> None:
    def all_fail(model: str, _prompt: str) -> str:
        raise RuntimeError(f"{model} offline")

    with pytest.raises(CouncilQuorumError):
        run_council("Review code", _cfg(), caller_fn=all_fail)
