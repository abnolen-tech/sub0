"""Guardrail and local Qwen4 provider wiring tests for Sub0."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sub0.agent import build_agent_tree, describe_agent_tree
from sub0.config import (
    DEFAULT_QWEN4_API_BASE,
    DEFAULT_QWEN4_MODEL,
    PaidModelBlockedError,
    UntrustedProviderError,
    load_config,
    validate_local_qwen4_endpoint,
    validate_model,
)


def test_qwen4_model_allowlisted_and_paid_openai_blocked() -> None:
    env = {
        "GOOGLE_GENAI_USE_VERTEXAI": "FALSE",
        "QWEN4_API_BASE": "http://127.0.0.1:8080/v1",
    }
    assert validate_model(DEFAULT_QWEN4_MODEL, env=env) == "openai/qwen4-7900xtx"

    for paid in ("openai/gpt-4o", "openai/gpt-4o-mini", "openai/o3-mini"):
        with pytest.raises(PaidModelBlockedError):
            validate_model(paid, env=env)


@pytest.mark.parametrize(
    "valid_url",
    [
        "http://localhost:8080/v1",
        "http://127.0.0.1:8080/v1",
        "http://[::1]:8080/v1",
        "https://127.0.0.1:8443/v1",
        "http://192.168.1.232:8080/v1",
        "http://10.0.0.5:8080/v1",
        "http://172.16.4.20:8080/v1",
        "http://172.31.255.10:8080/v1",
    ],
)
def test_validate_local_qwen4_endpoint_accepts_loopback_and_rfc1918(
    valid_url: str,
) -> None:
    assert validate_local_qwen4_endpoint(valid_url) == valid_url
    assert validate_local_qwen4_endpoint(env={"QWEN4_API_BASE": valid_url}) == valid_url


def test_validate_local_qwen4_endpoint_defaults_to_loopback() -> None:
    assert validate_local_qwen4_endpoint(env={}) == DEFAULT_QWEN4_API_BASE


@pytest.mark.parametrize(
    "blocked_url",
    [
        "",
        "https://api.openai.com/v1",
        "http://example.com:8080/v1",
        "http://8.8.8.8:8080/v1",
        "http://172.32.0.1:8080/v1",
        "http://169.254.169.254/latest",
        "ftp://127.0.0.1:8080/v1",
        "file:///C:/secrets.txt",
        "127.0.0.1:8080/v1",
    ],
)
def test_validate_local_qwen4_endpoint_rejects_public_and_non_http(
    blocked_url: str,
) -> None:
    with pytest.raises(PaidModelBlockedError):
        validate_local_qwen4_endpoint(blocked_url)
    with pytest.raises(UntrustedProviderError):
        validate_local_qwen4_endpoint(env={"QWEN4_API_BASE": blocked_url})


def test_qwen4_local_worker_registered_and_prioritized() -> None:
    env = {
        "GOOGLE_GENAI_USE_VERTEXAI": "FALSE",
        "QWEN4_API_BASE": "http://127.0.0.1:8080/v1",
        "QWEN4_API_KEY": "test-local-token",
    }
    cfg = load_config(env=env)
    assert cfg.include_qwen4 is True
    assert cfg.qwen4_model == "openai/qwen4-7900xtx"
    assert cfg.qwen4_api_base == "http://127.0.0.1:8080/v1"

    tree = build_agent_tree(cfg, env=env, check_ollama=False)
    assert tree.model == "gemini-4-hydrogen"
    assert tree.sub_agents[0].name == "qwen4_local_worker"

    qwen4_agent = tree.sub_agents[0]
    assert qwen4_agent.model.model == "openai/qwen4-7900xtx"
    assert qwen4_agent.model._additional_args["api_base"] == "http://127.0.0.1:8080/v1"
    assert qwen4_agent.model._additional_args["api_key"] == "test-local-token"
    assert qwen4_agent.model._additional_args["timeout"] == 120.0
    assert "127.0.0.1" in env["NO_PROXY"]
    assert "localhost" in env["NO_PROXY"]

    instruction_text = str(tree.instruction)
    assert "qwen4_local_worker" in instruction_text
    assert "heavy coding" in instruction_text.lower()
    assert "long-context" in instruction_text.lower()
    assert "private local-file" in instruction_text.lower()

    summary = describe_agent_tree(tree)
    assert summary["sub_agents"][0]["name"] == "qwen4_local_worker"
    assert summary["sub_agents"][0]["model"] == "openai/qwen4-7900xtx"


def test_sub0_local_provider_json_no_failover() -> None:
    provider_path = (
        Path(__file__).resolve().parents[1] / "config" / "sub0_local_provider.json"
    )
    data = json.loads(provider_path.read_text(encoding="utf-8"))
    assert data["provider_id"] == "qwen4-7900xtx"
    assert data["cost_per_1m_tokens_usd"] == 0.0
    assert data["failover"] == []
    assert data["api_base"] == "http://127.0.0.1:8080/v1"
