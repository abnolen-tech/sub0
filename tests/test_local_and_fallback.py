"""Tests for Sub0 --local routing, /health pre-flight, and 503/429 cloud-to-local fallback."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import google.genai as genai
import httpx
import pytest
from google.genai import errors as genai_errors

import sub0.cli as sub0_cli
from sub0.telemetry import load_runs


def test_cli_local_routes_directly_with_zero_genai_calls(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    monkeypatch.setenv("QWEN4_API_BASE", "http://127.0.0.1:8080/v1")
    monkeypatch.setenv("QWEN4_API_KEY", "local-test-secret")

    def forbid_genai_client(*args, **kwargs):
        raise AssertionError("google.genai.Client must not be called in --local mode")

    monkeypatch.setattr(genai, "Client", forbid_genai_client)

    health_calls: list[tuple[str, float]] = []

    def fake_get(url: str, *, timeout: float = 2.0, **kwargs):
        health_calls.append((url, timeout))
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(httpx, "get", fake_get)

    observed_agents: list[object] = []

    async def fake_run_live(prompt: str, agent: object) -> str:
        observed_agents.append(agent)
        return "local qwen4 response"

    monkeypatch.setattr(sub0_cli, "_run_live", fake_run_live)

    runs_file = tmp_path / "runs.jsonl"
    exit_code = sub0_cli.main(
        ["--local", "Write a fast binary search"],
        telemetry_path=runs_file,
    )

    assert exit_code == 0
    assert health_calls == [("http://127.0.0.1:8080/health", 2.0)]
    assert len(observed_agents) == 1
    local_agent = observed_agents[0]
    assert getattr(local_agent, "name") == "qwen4_local_worker"
    assert local_agent.model.model == "openai/qwen4-7900xtx"
    assert local_agent.model._additional_args["api_base"] == "http://127.0.0.1:8080/v1"

    captured = capsys.readouterr()
    assert "local qwen4 response" in captured.out
    assert "local-test-secret" not in captured.out
    assert "local-test-secret" not in captured.err

    runs = load_runs(runs_file)
    assert len(runs) == 1
    assert runs[0]["model"] == "openai/qwen4-7900xtx"
    assert runs[0]["mode"] == "local"
    assert runs[0]["status"] == "ok"
    assert runs[0]["zero_cost_verified"] is True


@pytest.mark.parametrize(
    ("exc_cls", "code", "status"),
    [
        (genai_errors.ServerError, 503, "UNAVAILABLE"),
        (genai_errors.ServerError, 429, "RESOURCE_EXHAUSTED"),
        (genai_errors.APIError, 429, "RESOURCE_EXHAUSTED"),
    ],
)
def test_cloud_transient_error_falls_back_to_qwen4_local_worker(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    exc_cls: type[genai_errors.APIError],
    code: int,
    status: str,
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-free-key")
    monkeypatch.setenv("QWEN4_API_BASE", "http://127.0.0.1:8080/v1")
    monkeypatch.setenv("QWEN4_API_KEY", "local-test-secret")

    async def instant_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", instant_sleep)
    monkeypatch.setattr(
        httpx,
        "get",
        lambda url, **kwargs: SimpleNamespace(status_code=200),
    )

    calls: list[str] = []

    async def fake_run_live(prompt: str, agent: object) -> str:
        agent_name = getattr(agent, "name", "")
        calls.append(agent_name)
        if agent_name == "sub0_orchestrator":
            raise exc_cls(
                code,
                {"error": {"code": code, "status": status, "message": f"{code} {status}"}},
            )
        return "served locally after cloud outage"

    monkeypatch.setattr(sub0_cli, "_run_live", fake_run_live)

    runs_file = tmp_path / "runs.jsonl"
    exit_code = sub0_cli.main(["Summarize local architecture"], telemetry_path=runs_file)

    assert exit_code == 0
    assert calls.count("sub0_orchestrator") == 4  # 1 initial + 3 retries
    assert calls[-1] == "qwen4_local_worker"

    captured = capsys.readouterr()
    assert "served locally after cloud outage" in captured.out
    assert "[FALLBACK] Gemini cloud returned 503/429; routing task locally to qwen4-7900xtx..." in captured.err

    runs = load_runs(runs_file)
    assert runs[-1]["model"] == "openai/qwen4-7900xtx"
    assert runs[-1]["mode"] == "fallback"
    assert runs[-1]["status"] == "ok"


def test_cloud_non_transient_400_does_not_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-free-key")
    monkeypatch.setenv("QWEN4_API_BASE", "http://127.0.0.1:8080/v1")

    async def fake_run_live(prompt: str, agent: object) -> str:
        raise genai_errors.APIError(
            400,
            {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "Bad Request"}},
        )

    monkeypatch.setattr(sub0_cli, "_run_live", fake_run_live)

    runs_file = tmp_path / "runs.jsonl"
    with pytest.raises(genai_errors.APIError):
        sub0_cli.main(["Hello"], telemetry_path=runs_file)

    runs = load_runs(runs_file)
    assert runs[-1]["status"] == "error"


def test_local_unreachable_health_prints_clean_actionable_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    monkeypatch.setenv("QWEN4_API_BASE", "http://127.0.0.1:8080/v1")

    def fail_health(url: str, **kwargs):
        raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(httpx, "get", fail_health)

    runs_file = tmp_path / "runs.jsonl"
    exit_code = sub0_cli.main(["--local", "Ping"], telemetry_path=runs_file)

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "Qwen4-HomeServer-7900XTX" in captured.err
    assert "http://127.0.0.1:8080/health" in captured.err
    assert "Traceback" not in captured.err


def test_local_mode_still_blocks_untrusted_public_endpoint(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    monkeypatch.setenv("QWEN4_API_BASE", "https://api.openai.com/v1")

    exit_code = sub0_cli.main(["--local", "Hello"], telemetry_path=tmp_path / "runs.jsonl")
    assert exit_code == 2
    assert "[BLOCKED]" in capsys.readouterr().err
