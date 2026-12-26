"""Tests for Sub0 telemetry rollup, circuit breaker, failover simulations & Qwen4 validator (Epics 7 & 8)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from sub0.qwen4_config_validator import validate_qwen4_command
from sub0.telemetry_rollup import (
    ProviderCircuitBreaker,
    compute_telemetry_rollup,
    run_with_failover,
)


def test_telemetry_rollup_percentiles_transitions_and_zero_cost() -> None:
    runs = [
        {"provider": "groq", "status": "ok", "http_status": 200, "latency_ms": 100, "cost_usd": 0.0},
        {"provider": "groq", "status": "ok", "http_status": 200, "latency_ms": 200, "cost_usd": 0.0},
        {"provider": "groq", "status": "error", "http_status": 429, "latency_ms": 50, "cost_usd": 0.0},
        {"provider": "groq", "status": "error", "http_status": 429, "latency_ms": 60, "cost_usd": 0.0},
        {"provider": "groq", "status": "error", "http_status": 503, "latency_ms": 70, "cost_usd": 0.0},
        {"provider": "local", "status": "ok", "http_status": 200, "latency_ms": 400, "cost_usd": 0.0},
    ]
    res = compute_telemetry_rollup(runs)
    assert res["total_runs"] == 6
    assert res["quota_protection"]["zero_cost_compliant"] is True
    groq = res["providers"]["groq"]
    assert groq["http_429_count"] == 2
    assert groq["http_503_count"] == 1
    assert groq["circuit_state"] == "OPEN"
    assert groq["p50_ms"] == 70.0
    assert groq["p95_ms"] == 200.0
    assert any(t["to"] == "OPEN" for t in res["circuit_transitions"])


def test_failover_simulation_429_503_exception_group_and_local_down() -> None:
    clock = {"t": 0.0}
    breakers = {
        "local": ProviderCircuitBreaker("local", failure_threshold=2, cooldown_sec=10.0, now_fn=lambda: clock["t"]),
        "groq": ProviderCircuitBreaker("groq", failure_threshold=2, cooldown_sec=10.0, now_fn=lambda: clock["t"]),
        "openrouter": ProviderCircuitBreaker("openrouter", failure_threshold=2, cooldown_sec=10.0, now_fn=lambda: clock["t"]),
    }

    def local_down() -> str:
        raise ConnectionRefusedError("127.0.0.1:8080 connection refused")

    def groq_group() -> str:
        raise BaseExceptionGroup("sub0 batch", [RuntimeError("HTTP 429 rate limit")])

    def or_503_then_ok() -> str:
        return "fallback-ok"

    out = run_with_failover(
        [("local", local_down), ("groq", groq_group), ("openrouter", or_503_then_ok)],
        breakers=breakers,
    )
    assert out["ok"] is True
    assert out["provider"] == "openrouter"
    assert out["attempts"][0]["reason"] == "local_offline"
    assert out["attempts"][1]["reason"] == "http_429"
    assert out["cost_usd"] == 0.0

    # Trip local breaker and verify cooldown -> HALF_OPEN -> CLOSED recovery
    run_with_failover([("local", local_down)], breakers=breakers)
    assert breakers["local"].state == "OPEN"
    clock["t"] = 12.0
    recovered = run_with_failover([("local", lambda: "back")], breakers=breakers)
    assert recovered["ok"] is True
    assert breakers["local"].state == "CLOSED"


def test_qwen4_config_validator() -> None:
    good = (
        "llama-server -m qwen4.gguf --host 127.0.0.1 --port 8080 "
        "-ctk q8_0 -ctv q8_0 --flash-attn auto -ot per_layer_token_embd=CPU"
    )
    assert validate_qwen4_command(good)["ok"] is True

    bad = "llama-server -m qwen4.gguf --host 0.0.0.0 --port 8081 -ctk f16"
    res = validate_qwen4_command(bad)
    assert res["ok"] is False
    assert any("127.0.0.1" in i for i in res["issues"])
    assert any("-ctk q8_0" in i for i in res["issues"])
    assert any("-ot per_layer_token_embd=CPU" in i for i in res["issues"])


def test_doctor_v2_markdown_and_json_export(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parent.parent / "scripts" / "zero_suite_doctor.py"
    spec = importlib.util.spec_from_file_location("zero_suite_doctor", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rep = mod.run_doctor(include_validators=False)
    assert rep["version"] == "2.0.0"
    assert len(rep["repos"]) == 6
    assert "# Zero-Suite Doctor v2 Health Summary" in rep["markdown_summary"]

    jp = tmp_path / "doctor_report.json"
    mp = tmp_path / "doctor_report.md"
    mod.write_doctor_reports(rep, json_path=jp, md_path=mp)
    assert jp.is_file() and mp.is_file()
