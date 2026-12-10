"""Smoke tests for Sub0 Phase 2 ($0.00 guardrails, retry logic, ADK tree, CLI)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from sub0.agent import build_agent_tree, is_ollama_reachable
from sub0.cli import main as sub0_main
from sub0.config import (
    DEFAULT_GROQ_MODEL,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OPENROUTER_MODEL,
    DEFAULT_ROOT_MODEL,
    PaidModelBlockedError,
    RateLimiter,
    RateLimitExceededError,
    TokenAndRateCaps,
    TokenCapExceededError,
    UntrustedProviderError,
    enforce_no_vertexai,
    load_config,
    validate_model,
    validate_ollama_base_url,
)
from sub0.retry import is_non_retryable_error, is_transient_error, retry_async
from sub0.telemetry import load_runs, record_run


class _HttpError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def test_allowlist_accepts_verified_zero_cost_models() -> None:
    env = {"GOOGLE_GENAI_USE_VERTEXAI": "FALSE"}
    assert validate_model(DEFAULT_ROOT_MODEL, env=env) == "gemini-4-hydrogen"
    assert validate_model(DEFAULT_GROQ_MODEL, env=env) == "groq/openai/gpt-oss-20b"
    assert validate_model(DEFAULT_OPENROUTER_MODEL, env=env) == "openrouter/openrouter/free"
    assert (
        validate_model("openrouter/qwen/qwen3-coder:free", env=env)
        == "openrouter/qwen/qwen3-coder:free"
    )
    assert (
        validate_model(
            DEFAULT_OLLAMA_MODEL,
            ollama_base_url="http://localhost:11434",
            env=env,
        )
        == "ollama_chat/gpt-oss:20b"
    )


@pytest.mark.parametrize(
    "bad_model",
    [
        "",
        "gemini-4-neon",
        "gemini-2.5-pro",
        "gemini-ultra",
        "gpt-4o",
        "claude-3-5-sonnet",
        "groq/nonexistent-paid-model",
        "openrouter/openai/gpt-4o",
        "openrouter/anthropic/claude-3.5-sonnet",
    ],
)
def test_allowlist_blocks_paid_or_unknown_models(bad_model: str) -> None:
    env = {"GOOGLE_GENAI_USE_VERTEXAI": "FALSE"}
    with pytest.raises(PaidModelBlockedError):
        validate_model(bad_model, env=env)


def test_vertexai_must_remain_false() -> None:
    with pytest.raises(PaidModelBlockedError):
        enforce_no_vertexai({"GOOGLE_GENAI_USE_VERTEXAI": "TRUE"})
    enforce_no_vertexai({"GOOGLE_GENAI_USE_VERTEXAI": "false"})


def test_ollama_loopback_only() -> None:
    assert validate_ollama_base_url("http://localhost:11434") == "http://localhost:11434"
    assert validate_ollama_base_url("http://127.0.0.1:11434") == "http://127.0.0.1:11434"
    assert validate_ollama_base_url("http://[::1]:11434") == "http://[::1]:11434"

    for remote in ("http://192.168.1.50:11434", "https://ollama.example.com"):
        with pytest.raises(UntrustedProviderError):
            validate_ollama_base_url(remote)


def test_token_and_rate_caps() -> None:
    caps = TokenAndRateCaps()
    assert caps.max_input_tokens == 8192
    assert caps.max_output_tokens == 4096
    assert caps.requests_per_minute == 15
    assert caps.requests_per_day == 250

    caps.check_token_caps(input_tokens=8192, output_tokens=4096)
    with pytest.raises(TokenCapExceededError):
        caps.check_token_caps(input_tokens=8193)
    with pytest.raises(TokenCapExceededError):
        caps.check_token_caps(output_tokens=4097)

    limiter = RateLimiter(caps=caps)
    for i in range(15):
        limiter.check_and_record(now=1000.0 + i * 0.1)
    with pytest.raises(RateLimitExceededError):
        limiter.check_and_record(now=1010.0)

    # Window clears after 60s
    limiter.check_and_record(now=1061.0)

    # Daily cap check
    daily_caps = TokenAndRateCaps(requests_per_minute=300, requests_per_day=250)
    daily_limiter = RateLimiter(caps=daily_caps)
    for i in range(250):
        daily_limiter.check_and_record(now=2000.0 + i * 0.01)
    with pytest.raises(RateLimitExceededError):
        daily_limiter.check_and_record(now=2100.0)


async def test_retry_transient_429_and_503_with_bounded_backoff() -> None:
    attempts = 0
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    async def flaky_call() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _HttpError(429, "429 RESOURCE_EXHAUSTED")
        if attempts == 2:
            raise _HttpError(503, "503 UNAVAILABLE")
        return "ok"

    result = await retry_async(
        flaky_call,
        max_retries=3,
        base_delay=1.0,
        max_delay=4.0,
        sleep_fn=fake_sleep,
        jitter_fn=lambda lo, hi: hi,
    )
    assert result == "ok"
    assert attempts == 3
    assert len(delays) == 2
    assert all(0.0 < d <= 4.0 for d in delays)


@pytest.mark.parametrize(
    "exc",
    [
        PaidModelBlockedError("blocked"),
        RateLimitExceededError("local rpm exceeded"),
        _HttpError(400, "400 Bad Request"),
        _HttpError(401, "401 Unauthorized"),
        _HttpError(403, "403 Forbidden"),
        _HttpError(404, "404 Not Found"),
    ],
)
async def test_retry_fails_fast_on_non_retryable_errors(exc: Exception) -> None:
    attempts = 0
    slept = False

    async def fake_sleep(_: float) -> None:
        nonlocal slept
        slept = True

    async def failing_call() -> str:
        nonlocal attempts
        attempts += 1
        raise exc

    assert is_non_retryable_error(exc) is True
    assert is_transient_error(exc) is False

    with pytest.raises(type(exc)):
        await retry_async(failing_call, max_retries=3, sleep_fn=fake_sleep)

    assert attempts == 1
    assert slept is False


def test_agent_tree_and_cli_dry_run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")

    cfg = load_config(
        env={
            "GOOGLE_GENAI_USE_VERTEXAI": "FALSE",
            "OLLAMA_MODEL": "gpt-oss:20b",
        }
    )
    tree = build_agent_tree(
        cfg,
        env={"GOOGLE_GENAI_USE_VERTEXAI": "FALSE"},
        ollama_probe=lambda _: True,
    )
    assert tree.name == "sub0_orchestrator"
    assert tree.model == "gemini-4-hydrogen"
    assert len(tree.sub_agents) == 2
    assert len(tree.tools) == 1

    runs_file = tmp_path / "runs.jsonl"
    exit_code = sub0_main(["--dry-run"], telemetry_path=runs_file)
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry-run"
    assert payload["root_agent"]["model"] == "gemini-4-hydrogen"
    assert payload["google_genai_use_vertexai"] == "FALSE"
    assert payload["caps"]["max_input_tokens"] == 8192
    assert payload["caps"]["max_output_tokens"] == 4096
    assert payload["caps"]["requests_per_minute"] == 15
    assert payload["caps"]["requests_per_day"] == 250
    sub_models = {s["model"] for s in payload["sub_agents"]}
    assert "groq/openai/gpt-oss-20b" in sub_models
    assert "openrouter/openrouter/free" in sub_models


def test_cli_blocks_paid_model_override(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = sub0_main(["--root-model", "gemini-4-neon", "--dry-run"])
    assert exit_code == 2
    assert "[BLOCKED]" in capsys.readouterr().err


def test_telemetry_jsonl_logging_and_stats_empty_and_populated(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    runs_file = tmp_path / ".sub0" / "runs.jsonl"

    # Empty / missing runs.jsonl
    assert sub0_main(["--stats"], telemetry_path=runs_file) == 0
    empty_out = capsys.readouterr().out
    assert "Total runs          : 0" in empty_out
    assert "Zero-cost verified  : 0 / 0" in empty_out

    # Populated runs.jsonl
    record_run(
        model="gemini-4-hydrogen",
        mode="live",
        task="prompt(12 chars)",
        status="ok",
        zero_cost_verified=True,
        telemetry_path=runs_file,
    )
    record_run(
        model="groq/openai/gpt-oss-20b",
        mode="dry-run",
        task="validate-agent-tree",
        status="ok",
        zero_cost_verified=True,
        telemetry_path=runs_file,
    )

    loaded = load_runs(runs_file)
    assert len(loaded) == 2
    assert all(entry["zero_cost_verified"] is True for entry in loaded)
    raw_text = runs_file.read_text(encoding="utf-8")
    assert "API_KEY" not in raw_text
    assert "Authorization" not in raw_text

    assert sub0_main(["--stats"], telemetry_path=runs_file) == 0
    stats_out = capsys.readouterr().out
    assert "Total runs          : 2" in stats_out
    assert "Zero-cost verified  : 2 / 2" in stats_out
    assert "gemini-4-hydrogen" in stats_out
    assert "groq/openai/gpt-oss-20b" in stats_out


def test_ollama_preflight_fallback_when_unreachable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_get(*args, **kwargs):
        raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(httpx, "get", fail_get)
    assert is_ollama_reachable("http://localhost:11434") is False

    env = {"GOOGLE_GENAI_USE_VERTEXAI": "FALSE", "OLLAMA_MODEL": "gpt-oss:20b"}
    cfg = load_config(env=env)
    tree = build_agent_tree(cfg, env=env, check_ollama=True)

    # NO_PROXY loopback bypass preserved
    for host in ("127.0.0.1", "localhost", "::1"):
        assert host in env["NO_PROXY"]
        assert host in env["no_proxy"]

    # Ollama skipped cleanly; free cloud workers remain
    assert len(tree.tools) == 0
    assert len(tree.sub_agents) == 2
    assert "falling back to free cloud workers" in capsys.readouterr().err
