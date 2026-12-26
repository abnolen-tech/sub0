"""Epic 43: Deterministic offline JSONL task replay harness tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sub0.task_replay import classify_trace_event, replay_jsonl_trace


def test_replay_jsonl_idempotent_offline(tmp_path: Path) -> None:
    trace = tmp_path / "trace.jsonl"
    events = [
        {"task_id": "t1", "status_code": 200, "ok": True, "provider": "gemini_free"},
        {"task_id": "t1", "status_code": 503, "error": "duplicate late retry"},
        {"task_id": "t2", "status_code": 429, "error": "RESOURCE_EXHAUSTED"},
        {"task_id": "t2", "status_code": 429, "error": "already recovered"},
        {"task_id": "t3", "status_code": 401, "error": "UNAUTHORIZED"},
        {"task_id": "t4", "status_code": 503, "error": "UNAVAILABLE"},
        {"task_id": "t5", "status_code": 403, "error": "FORBIDDEN"},
    ]
    trace.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    rep1 = replay_jsonl_trace(trace)
    rep2 = replay_jsonl_trace(trace)
    assert rep1 == rep2
    assert rep1["external_calls"] == 0
    assert rep1["spend_usd"] == 0.0
    assert rep1["processed"] == 5
    assert rep1["skipped_duplicates"] == 2
    assert rep1["counts"] == {
        "completed": 1,
        "fallback_local": 2,
        "fail_fast": 2,
        "halt_unknown": 0,
    }


def test_replay_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        replay_jsonl_trace(tmp_path / "missing.jsonl")


@pytest.mark.parametrize(
    "ev,exp_decision",
    [
        ({"task_id": "a", "status_code": 200, "ok": True}, "completed"),
        ({"task_id": "b", "status_code": 429}, "fallback_local"),
        ({"task_id": "c", "status_code": 503}, "fallback_local"),
        ({"task_id": "d", "status_code": 401}, "fail_fast"),
        ({"task_id": "e", "status_code": 403}, "fail_fast"),
        ({"task_id": "f", "status_code": 400}, "fail_fast"),
        ({"task_id": "g", "status_code": 500, "error": "mystery"}, "halt_unknown"),
    ],
)
def test_classify_trace_event_matrix(ev: dict, exp_decision: str) -> None:
    assert classify_trace_event(ev)["decision"] == exp_decision
