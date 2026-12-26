"""Wave 4 Phase S7: AST contract compiler, fault-injected replay & Doctor v4 tests (Epics 37–42)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from sub0.contract_compiler import (
    compile_contract_graph,
    extract_kotlin_contracts,
    extract_python_contracts,
)
from sub0.task_replay import diff_replay_snapshots, replay_jsonl_trace, replay_jsonl_with_faults

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import zero_suite_doctor as doctor


def test_compile_real_cross_repo_contract_graph_zero_drift() -> None:
    """Real cross-repo AST compile across command-center, ZCO, CarBuyingAI, Touch0 & Hub0."""
    g = compile_contract_graph()
    assert g["ok"] is True
    assert g["drift_errors"] == 0
    assert g["python_contracts"] >= 6
    assert g["kotlin_contracts"] >= 1
    assert g["hub0_yaml"]["dashboard_yaml_count"] >= 50


def test_extract_python_and_kotlin_contracts_unit(tmp_path: Path) -> None:
    py_file = tmp_path / "sample.py"
    py_file.write_text(
        "from dataclasses import dataclass\n"
        "@dataclass(frozen=True)\n"
        "class SampleDto:\n"
        "    name: str\n"
        "    count: int\n",
        encoding="utf-8",
    )
    py_c = extract_python_contracts(py_file, pillar="sub0")
    assert len(py_c) == 1 and py_c[0]["name"] == "SampleDto"
    assert [f["name"] for f in py_c[0]["fields"]] == ["name", "count"]

    kt_file = tmp_path / "Models.kt"
    kt_file.write_text(
        "data class TouchPayload(\n"
        "    val title: String,\n"
        "    val severity: Int = 0\n"
        ")\n",
        encoding="utf-8",
    )
    kt_c = extract_kotlin_contracts(kt_file, pillar="touch0")
    assert len(kt_c) == 1 and kt_c[0]["name"] == "TouchPayload"
    assert [f["name"] for f in kt_c[0]["fields"]] == ["title", "severity"]


def test_contract_compiler_detects_missing_sources(tmp_path: Path) -> None:
    g = compile_contract_graph(scratch_root=tmp_path, out_path=None)
    assert g["ok"] is False
    assert g["drift_errors"] > 0


@pytest.mark.parametrize(
    "task_id,fault_code,expected_decision",
    [
        ("t1", 429, "fallback_local"),
        ("t1", 503, "fallback_local"),
        ("t1", 401, "fail_fast"),
        ("t1", 403, "fail_fast"),
        ("t1", 400, "fail_fast"),
        ("t1", 500, "halt_unknown"),
        ("t2", 429, "fallback_local"),
        ("t2", 503, "fallback_local"),
        ("t2", 401, "fail_fast"),
        ("t2", 403, "fail_fast"),
        ("t3", 503, "fallback_local"),
        ("t3", 403, "fail_fast"),
    ],
)
def test_replay_fault_injection_and_snapshot_diff_matrix(
    tmp_path: Path, task_id: str, fault_code: int, expected_decision: str
) -> None:
    trace = tmp_path / "trace.jsonl"
    events = [
        {"task_id": "t1", "status_code": 200, "ok": True},
        {"task_id": "t2", "status_code": 200, "ok": True},
        {"task_id": "t3", "status_code": 200, "ok": True},
    ]
    trace.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    base = replay_jsonl_trace(trace)
    faulted = replay_jsonl_with_faults(trace, fault_map={task_id: fault_code})
    assert faulted["injected_faults"] == 1
    assert faulted["external_calls"] == 0
    assert faulted["spend_usd"] == 0.0

    diff = diff_replay_snapshots(base, faulted)
    assert diff["identical"] is False
    assert diff["changed_count"] == 1
    assert diff["changes"][0] == {
        "task_id": task_id,
        "baseline": "completed",
        "candidate": expected_decision,
    }


def test_doctor_v4_reports_omega_gates() -> None:
    rep = doctor.run_doctor(include_validators=False)
    assert rep["version"] == "3.0.0"
    assert rep["doctor_v4_version"] == "4.0.0"
    assert "v4_omega_gates" in rep
    gates = rep["v4_omega_gates"]
    assert set(gates.keys()) == {"fuzz_100k", "mutation_audit", "contract_graph", "touch0_apk_budget"}
    assert gates["fuzz_100k"]["ok"] is True
    assert gates["mutation_audit"]["ok"] is True
    assert gates["contract_graph"]["ok"] is True


@pytest.mark.parametrize("limit", [1, 2, 5, 10, 15, 20])
def test_dag_scheduler_scales_linear_chains(limit: int) -> None:
    from sub0.dag_scheduler import DagScheduler, DagTask

    tasks = [
        DagTask(
            f"n{i}",
            (lambda deps, idx=i: idx if idx == 0 else deps[f"n{idx-1}"] + idx),
            deps=() if i == 0 else (f"n{i-1}",),
        )
        for i in range(limit)
    ]
    res = DagScheduler(tasks, max_workers=3).run()
    assert all(r.status == "done" for r in res.values())
    assert res[f"n{limit-1}"].value == sum(range(limit))


@pytest.mark.parametrize("priority_val", [-10, -1, 0, 1, 5, 10, 100])
def test_dag_priority_single_node_determinism(priority_val: int) -> None:
    from sub0.dag_scheduler import DagScheduler, DagTask

    sched = DagScheduler([DagTask("only", lambda _: priority_val, priority=priority_val)])
    assert sched.topological_order() == ["only"]
    assert sched.run()["only"].value == priority_val


@pytest.mark.parametrize(
    "status_code,expected_ok",
    [
        (200, True),
        (429, False),
        (503, False),
        (401, False),
        (403, False),
    ],
)
def test_replay_diff_identical_when_no_faults(tmp_path: Path, status_code: int, expected_ok: bool) -> None:
    trace = tmp_path / "t.jsonl"
    trace.write_text(json.dumps({"task_id": "x1", "status_code": status_code, "ok": expected_ok}) + "\n", encoding="utf-8")
    r1 = replay_jsonl_trace(trace)
    r2 = replay_jsonl_with_faults(trace, fault_map={})
    assert diff_replay_snapshots(r1, r2)["identical"] is True
