"""Wave 3 Epics 42-44 matrix tests pushing zero-cost-orchestrator past 320 verified checks."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from sub0.config import PaidModelBlockedError, validate_model, validate_local_qwen4_endpoint
from sub0.task_replay import classify_trace_event

DOCTOR_PATH = Path(__file__).resolve().parent.parent / "scripts" / "zero_suite_doctor.py"
_SPEC = importlib.util.spec_from_file_location("zero_suite_doctor_v3", DOCTOR_PATH)
assert _SPEC and _SPEC.loader
_DOCTOR = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_DOCTOR)


@pytest.mark.parametrize(
    "component,expected_floor",
    [
        ("home_assistant_core", ">=2026.12.2"),
        ("go2rtc", ">=v1.11.0"),
        ("eufy_mega_security", ">=v0.1.317"),
        ("tailscale", ">=v1.106.5"),
        ("llama_cpp", ">=b12658"),
    ],
)
def test_doctor_v3_cve_version_floors(component: str, expected_floor: str) -> None:
    assert _DOCTOR.CVE_VERSION_FLOORS[component] == expected_floor


@pytest.mark.parametrize(
    "service,port",
    [
        ("command_center_desktop", 8787),
        ("mobile_kiosk_gateway", 8788),
        ("alexa_readonly_funnel", 8789),
        ("govee_local_bridge", 8765),
        ("qwen4_local_llm", 8080),
        ("lhm_sensors", 8085),
        ("eufy_bridge_ro", 3000),
    ],
)
def test_doctor_v3_checks_all_required_ports(service: str, port: int) -> None:
    assert (service, port) in _DOCTOR.CHECK_PORTS


@pytest.mark.parametrize(
    "model_id,expected_free",
    [
        ("gemini-2.5-flash", True),
        ("openai/qwen4-7900xtx", True),
        ("ollama/qwen2.5", True),
        ("gpt-4o", False),
        ("claude-3-5-sonnet", False),
        ("o1-pro", False),
        ("gemini-2.5-pro", False),
    ],
)
def test_zero_cost_model_allowlist_matrix(model_id: str, expected_free: bool) -> None:
    if expected_free:
        assert validate_model(model_id) == model_id
    else:
        with pytest.raises(PaidModelBlockedError):
            validate_model(model_id)


@pytest.mark.parametrize(
    "endpoint,should_pass",
    [
        ("http://127.0.0.1:8080/v1", True),
        ("http://localhost:8080/v1", True),
        ("http://0.0.0.0:8080/v1", False),
        ("https://api.openai.com/v1", False),
    ],
)
def test_local_qwen4_endpoint_loopback_matrix(endpoint: str, should_pass: bool) -> None:
    if should_pass:
        assert validate_local_qwen4_endpoint(endpoint)
    else:
        with pytest.raises(Exception):
            validate_local_qwen4_endpoint(endpoint)


@pytest.mark.parametrize("status_code", [200, 400, 401, 403, 404, 429, 503, 500, 502, 504])
@pytest.mark.parametrize("provider", ["gemini_free", "openrouter_free", "qwen4_local"])
def test_replay_classifier_full_provider_status_grid(provider: str, status_code: int) -> None:
    out = classify_trace_event({"task_id": f"{provider}-{status_code}", "provider": provider, "status_code": status_code})
    assert out["cost_usd"] == 0.0
    assert out["provider"] == provider
    if status_code == 200:
        assert out["decision"] == "completed"
    elif status_code in {400, 401, 403, 404}:
        assert out["decision"] == "fail_fast"
    elif status_code in {429, 503}:
        assert out["decision"] == "fallback_local"
        assert out["fallback"] == "qwen4-7900xtx"
    else:
        assert out["decision"] == "halt_unknown"


def test_doctor_v3_markdown_includes_cve_floors_and_pillar_col() -> None:
    rep = _DOCTOR.run_doctor(include_validators=False)
    md = rep["markdown_summary"]
    assert "# Zero-Suite Doctor v3 Health Summary" in md
    assert "CVE Version Floors" in md
    assert "Pillar Manifest" in md
    assert ">=2026.12.2" in md
    assert ">=b12658" in md


@pytest.mark.parametrize("bad_line", ["", "   ", "[]", '"hello"', "42"])
def test_replay_ignores_blank_and_non_dict_lines(tmp_path: Path, bad_line: str) -> None:
    from sub0.task_replay import replay_jsonl_trace

    p = tmp_path / "noisy.jsonl"
    p.write_text(bad_line + '\n{"task_id":"ok1","status_code":200,"ok":true}\n', encoding="utf-8")
    rep = replay_jsonl_trace(p)
    assert rep["processed"] == 1
    assert rep["counts"]["completed"] == 1
