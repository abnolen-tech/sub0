"""Unit tests for Batch 4 Sub0 ideas (IDEA-009, IDEA-010, IDEA-069)."""

from __future__ import annotations

from sub0 import agent, config, verify


def test_trim_context_sections_prioritizes_errors_and_diffs() -> None:
    sections = [
        {"kind": "boilerplate", "text": "B" * 400},
        {"kind": "error", "text": "ERROR: boom"},
        {"kind": "diff", "text": "DIFF: +line"},
    ]
    res = config.trim_context_sections(sections, max_tokens=20)
    assert "ERROR: boom" in res["text"]
    assert "DIFF: +line" in res["text"]
    assert res["estimated_tokens"] <= 20
    assert res["kept_count"] >= 2


def test_run_with_fast_fail_retry_aborts_early_on_refused() -> None:
    calls = 0

    def _refused():
        nonlocal calls
        calls += 1
        raise ConnectionError("Connection refused (WinError 10061)")

    r1 = agent.run_with_fast_fail_retry(_refused)
    assert r1["ok"] is False
    assert r1["aborted_early"] is True
    assert r1["failure_class"] == "connection_refused"
    assert calls == 1

    # Retryable timeout retries and succeeds on attempt 2
    tcalls = 0
    delays: list[float] = []

    def _flaky():
        nonlocal tcalls
        tcalls += 1
        if tcalls == 1:
            raise TimeoutError("timed out")
        return "ok"

    r2 = agent.run_with_fast_fail_retry(_flaky, sleep_fn=delays.append)
    assert r2["ok"] is True
    assert r2["result"] == "ok"
    assert r2["attempts"] == 2
    assert delays == [0.5]


def test_check_qwen4_config_drift_table() -> None:
    runtime = {"winning_config": {"context_size": 32768, "kv_cache_type_k": "q8_0", "kv_cache_type_v": "q8_0"}}
    synced = {
        "model": "qwen4-7900xtx",
        "base_url": "http://127.0.0.1:8080/v1",
        "kv_cache_type": "q8_0 / q8_0",
        "models": [{"id": "qwen4-7900xtx", "context_window": 32768}],
    }
    ok_res = verify.check_qwen4_config_drift(synced, runtime)
    assert ok_res["in_sync"] is True
    assert ok_res["exit_code"] == 0
    assert "| Field |" in ok_res["table"]

    drifted = {
        "model": "qwen4-7900xtx",
        "base_url": "http://127.0.0.1:8080/v1",
        "kv_cache_type": "q4_0 / q4_0",
        "models": [{"id": "qwen4-7900xtx", "context_window": 16384}],
    }
    bad_res = verify.check_qwen4_config_drift(drifted, runtime)
    assert bad_res["in_sync"] is False
    assert bad_res["exit_code"] == 1
    assert "DRIFT" in bad_res["table"]
