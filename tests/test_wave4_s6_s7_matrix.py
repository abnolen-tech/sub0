"""Wave 4 S6/S7 extended matrix tests for DAG scheduler, rate limiter, breaker & AST compiler."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from sub0.contract_compiler import extract_kotlin_contracts, extract_python_contracts
from sub0.dag_scheduler import CycleDetectedError, DagScheduler, DagTask, MissingDependencyError
from sub0.rate_limiter import CircuitBreaker, FreeRouterV4, OpenRouterFreeRateLimiter


@pytest.mark.parametrize("workers,task_count", list(itertools.product((1, 2, 4), (1, 3, 6, 10))))
def test_dag_fanout_worker_and_size_matrix(workers: int, task_count: int) -> None:
    tasks = [DagTask("root", lambda _: 1, priority=10)]
    for i in range(task_count):
        tasks.append(DagTask(f"leaf_{i}", lambda deps, k=i: deps["root"] + k, deps=("root",), priority=i))
    tasks.append(
        DagTask("join", lambda deps, n=task_count: sum(deps[f"leaf_{i}"] for i in range(n)), deps=tuple(f"leaf_{i}" for i in range(task_count)))
    )
    res = DagScheduler(tasks, max_workers=workers).run()
    assert all(r.status == "done" for r in res.values())
    assert res["join"].value == sum(1 + i for i in range(task_count))


@pytest.mark.parametrize("max_retries", [0, 1, 2, 3, 4])
def test_dag_retry_attempts_match_budget(max_retries: int) -> None:
    seen = 0

    def _fail(_deps):
        nonlocal seen
        seen += 1
        raise RuntimeError("boom")

    res = DagScheduler([DagTask("t", _fail, max_retries=max_retries)]).run()
    assert res["t"].status == "failed"
    assert res["t"].attempts == max_retries + 1
    assert seen == max_retries + 1


@pytest.mark.parametrize("chain_len", [2, 3, 4, 5])
def test_dag_detects_n_node_cycles(chain_len: int) -> None:
    tasks = [
        DagTask(f"c{i}", lambda _: i, deps=(f"c{(i + 1) % chain_len}",))
        for i in range(chain_len)
    ]
    with pytest.raises(CycleDetectedError):
        DagScheduler(tasks)


@pytest.mark.parametrize("rpm,rpd", [(1, 1), (2, 5), (5, 10), (10, 20), (20, 50)])
def test_rate_limiter_enforces_both_caps(rpm: int, rpd: int) -> None:
    now = [0.0]
    lim = OpenRouterFreeRateLimiter(rpm_limit=rpm, rpd_limit=rpd, now_fn=lambda: now[0])
    for i in range(rpm):
        d = lim.acquire()
        assert d.allowed is True and d.rpm_used == i + 1
    blocked = lim.acquire()
    assert blocked.allowed is False
    assert blocked.reason in {"rpm_exceeded", "rpd_exceeded"}
    assert blocked.retry_after_sec > 0.0


@pytest.mark.parametrize("qwen_up", [True, False])
@pytest.mark.parametrize("or_fails", [True, False])
def test_free_router_v4_decision_matrix(qwen_up: bool, or_fails: bool) -> None:
    lim = OpenRouterFreeRateLimiter(rpm_limit=5, rpd_limit=5, now_fn=lambda: 1.0)
    cb = CircuitBreaker(failure_threshold=2, cooldown_sec=10.0, now_fn=lambda: 1.0)
    router = FreeRouterV4(limiter=lim, breaker=cb, qwen4_health_fn=lambda: qwen_up)
    out = router.execute_with_failover(
        openrouter_fn=(lambda: (_ for _ in ()).throw(RuntimeError("429"))) if or_fails else (lambda: "or_ok"),
        qwen4_fn=lambda: "qwen_ok",
    )
    assert out["cost_usd"] == 0.0
    if not or_fails:
        assert out["ok"] is True and out["provider"] == "openrouter_free"
    elif qwen_up:
        assert out["ok"] is True and out["provider"] == "local_qwen4"
    else:
        assert out["ok"] is False and out["provider"] == "none"


@pytest.mark.parametrize("cls_kind", ["dataclass", "pydantic"])
@pytest.mark.parametrize("field_count", [1, 2, 3, 5])
def test_ast_python_contract_extraction_matrix(tmp_path: Path, cls_kind: str, field_count: int) -> None:
    py_file = tmp_path / f"{cls_kind}_{field_count}.py"
    header = "from dataclasses import dataclass\n@dataclass\nclass C:\n" if cls_kind == "dataclass" else "from pydantic import BaseModel\nclass C(BaseModel):\n"
    body = "".join(f"    f{i}: int\n" for i in range(field_count))
    py_file.write_text(header + body, encoding="utf-8")
    out = extract_python_contracts(py_file, pillar="sub0")
    assert len(out) == 1
    assert out[0]["kind"] == cls_kind
    assert len(out[0]["fields"]) == field_count


@pytest.mark.parametrize("visibility", ["", "public ", "internal ", "private "])
@pytest.mark.parametrize("kw", ["val", "var"])
def test_ast_kotlin_data_class_visibility_matrix(tmp_path: Path, visibility: str, kw: str) -> None:
    kt = tmp_path / "Sample.kt"
    kt.write_text(f"{visibility}data class Sample(\n    {kw} id: String,\n    {kw} ok: Boolean = true\n)\n", encoding="utf-8")
    out = extract_kotlin_contracts(kt, pillar="touch0")
    assert len(out) == 1 and out[0]["name"] == "Sample"
    assert [f["name"] for f in out[0]["fields"]] == ["id", "ok"]


@pytest.mark.parametrize("bad_id", ["", "   "])
def test_dag_rejects_empty_task_id(bad_id: str) -> None:
    with pytest.raises(ValueError):
        DagScheduler([DagTask(bad_id, lambda _: 1)])


def test_dag_rejects_duplicate_and_missing_dep() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        DagScheduler([DagTask("dup", lambda _: 1), DagTask("dup", lambda _: 2)])
    with pytest.raises(MissingDependencyError):
        DagScheduler([DagTask("a", lambda _: 1, deps=("missing_node",))])


@pytest.mark.parametrize("cooldown", [0.5, 5.0, 30.0])
def test_circuit_breaker_respects_cooldown_boundary(cooldown: float) -> None:
    now = [0.0]
    cb = CircuitBreaker(failure_threshold=1, cooldown_sec=cooldown, now_fn=lambda: now[0])
    cb.record_failure()
    assert cb.state == "OPEN"
    now[0] = cooldown - 0.01
    assert cb.state == "OPEN"
    now[0] = cooldown + 0.01
    assert cb.state == "HALF_OPEN"


@pytest.mark.parametrize("ok_count,fail_count", [(0, 0), (1, 0), (0, 1), (3, 2), (5, 5), (10, 4)])
def test_rate_limiter_stats_track_mixed_outcomes(ok_count: int, fail_count: int) -> None:
    lim = OpenRouterFreeRateLimiter(rpm_limit=50, rpd_limit=50, now_fn=lambda: 10.0)
    for _ in range(ok_count):
        assert lim.acquire().allowed is True
        lim.record_outcome(ok=True)
    for _ in range(fail_count):
        assert lim.acquire().allowed is True
        lim.record_outcome(ok=False)
    st = lim.stats()
    assert st["succeeded_calls"] == ok_count
    assert st["failed_calls"] == fail_count
    assert st["rpm_used"] == ok_count + fail_count
    assert st["rpd_used"] == ok_count + fail_count


@pytest.mark.parametrize("corrupt_body", ["{broken", "[]", "null", ""])
def test_dag_scheduler_survives_corrupt_checkpoint_file(tmp_path: Path, corrupt_body: str) -> None:
    ckpt = tmp_path / "bad_ckpt.json"
    ckpt.write_text(corrupt_body, encoding="utf-8")
    res = DagScheduler([DagTask("solo", lambda _: 99)], checkpoint_path=ckpt).run(resume=True)
    assert res["solo"].status == "done" and res["solo"].value == 99 and res["solo"].from_checkpoint is False

