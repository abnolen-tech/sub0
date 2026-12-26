"""Deterministic offline JSONL task replay harness for Zero-Cost Orchestrator (Epic 43).

Replays recorded failure/recovery traces completely offline ($0.00 external calls)
and verifies idempotent recovery semantics.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sub0.retry import is_non_retryable_error, is_transient_error


def _status_exc(status_code: int, message: str = "") -> Exception:
    exc = RuntimeError(message or f"HTTP {status_code}")
    exc.status_code = int(status_code)  # type: ignore[attr-defined]
    return exc


def classify_trace_event(event: dict[str, Any]) -> dict[str, Any]:
    """Deterministically classify one recorded task event without network I/O."""
    task_id = str(event.get("task_id") or "unknown")
    status = event.get("status_code")
    msg = str(event.get("error") or event.get("message") or "")
    provider = str(event.get("provider") or "gemini_free")
    if event.get("ok") is True or status == 200:
        return {
            "task_id": task_id,
            "provider": provider,
            "decision": "completed",
            "fallback": None,
            "cost_usd": 0.0,
        }
    code = int(status) if isinstance(status, int) and not isinstance(status, bool) else 500
    exc = _status_exc(code, msg)
    if is_non_retryable_error(exc):
        return {
            "task_id": task_id,
            "provider": provider,
            "decision": "fail_fast",
            "fallback": None,
            "cost_usd": 0.0,
        }
    if is_transient_error(exc):
        return {
            "task_id": task_id,
            "provider": provider,
            "decision": "fallback_local",
            "fallback": "qwen4-7900xtx",
            "cost_usd": 0.0,
        }
    return {
        "task_id": task_id,
        "provider": provider,
        "decision": "halt_unknown",
        "fallback": None,
        "cost_usd": 0.0,
    }


def replay_jsonl_trace(trace_path: Path) -> dict[str, Any]:
    """Replay all JSONL events offline and return idempotent summary report."""
    if not trace_path.is_file():
        raise FileNotFoundError(f"Trace file not found: {trace_path}")
    results: list[dict[str, Any]] = []
    seen_completed: set[str] = set()
    skipped_duplicates = 0
    for raw_line in trace_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        ev = json.loads(line)
        if not isinstance(ev, dict):
            continue
        tid = str(ev.get("task_id") or "")
        if tid and tid in seen_completed:
            skipped_duplicates += 1
            continue
        outcome = classify_trace_event(ev)
        if outcome["decision"] in {"completed", "fallback_local"} and tid:
            seen_completed.add(tid)
        results.append(outcome)
    return {
        "ok": True,
        "external_calls": 0,
        "spend_usd": 0.0,
        "processed": len(results),
        "skipped_duplicates": skipped_duplicates,
        "counts": {
            "completed": sum(1 for r in results if r["decision"] == "completed"),
            "fallback_local": sum(1 for r in results if r["decision"] == "fallback_local"),
            "fail_fast": sum(1 for r in results if r["decision"] == "fail_fast"),
            "halt_unknown": sum(1 for r in results if r["decision"] == "halt_unknown"),
        },
        "results": results,
    }


def replay_jsonl_with_faults(
    trace_path: Path,
    *,
    fault_map: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Replay JSONL trace offline while injecting synthetic HTTP fault codes per task_id."""
    if not trace_path.is_file():
        raise FileNotFoundError(f"Trace file not found: {trace_path}")
    faults = dict(fault_map or {})
    results: list[dict[str, Any]] = []
    injected_count = 0
    for raw_line in trace_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        ev = json.loads(line)
        if not isinstance(ev, dict):
            continue
        tid = str(ev.get("task_id") or "")
        if tid in faults:
            ev = {**ev, "ok": False, "status_code": int(faults[tid]), "error": f"injected_http_{int(faults[tid])}"}
            injected_count += 1
        outcome = classify_trace_event(ev)
        outcome["fault_injected"] = tid in faults
        results.append(outcome)
    return {
        "ok": True,
        "external_calls": 0,
        "spend_usd": 0.0,
        "injected_faults": injected_count,
        "processed": len(results),
        "counts": {
            "completed": sum(1 for r in results if r["decision"] == "completed"),
            "fallback_local": sum(1 for r in results if r["decision"] == "fallback_local"),
            "fail_fast": sum(1 for r in results if r["decision"] == "fail_fast"),
            "halt_unknown": sum(1 for r in results if r["decision"] == "halt_unknown"),
        },
        "results": results,
    }


def diff_replay_snapshots(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Return exact task-level decision diffs between two replay reports."""
    base_map = {str(r.get("task_id")): r.get("decision") for r in baseline.get("results") or []}
    cand_map = {str(r.get("task_id")): r.get("decision") for r in candidate.get("results") or []}
    changed: list[dict[str, Any]] = []
    for tid in sorted(set(base_map) | set(cand_map)):
        if base_map.get(tid) != cand_map.get(tid):
            changed.append({
                "task_id": tid,
                "baseline": base_map.get(tid),
                "candidate": cand_map.get(tid),
            })
    return {
        "identical": len(changed) == 0,
        "changed_count": len(changed),
        "changes": changed,
    }
