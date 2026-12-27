"""Deterministic DAG task scheduler with parallel fan-out, retries & checkpoint resume (Wave 4 S6)."""

from __future__ import annotations

import concurrent.futures
import heapq
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


class CycleDetectedError(ValueError):
    """Raised when the task graph contains a dependency cycle."""


class MissingDependencyError(ValueError):
    """Raised when a task references an unknown dependency ID."""


@dataclass(frozen=True)
class DagTask:
    task_id: str
    fn: Callable[[dict[str, Any]], Any]
    deps: tuple[str, ...] = ()
    priority: int = 0  # higher runs first
    max_retries: int = 1


@dataclass
class DagResult:
    status: str  # "done" | "failed" | "skipped_dependency"
    attempts: int = 0
    value: Any = None
    error: str | None = None
    elapsed_ms: float = 0.0
    from_checkpoint: bool = False


class DagScheduler:
    """Thread-safe deterministic DAG scheduler with cycle check, priority queue & checkpointing."""

    def __init__(
        self,
        tasks: list[DagTask],
        *,
        max_workers: int = 4,
        checkpoint_path: Path | None = None,
    ) -> None:
        self.tasks: dict[str, DagTask] = {}
        for t in tasks:
            tid = str(t.task_id).strip()
            if not tid:
                raise ValueError("Task ID cannot be empty.")
            if tid in self.tasks:
                raise ValueError(f"Duplicate task ID: {tid!r}")
            self.tasks[tid] = DagTask(
                task_id=tid,
                fn=t.fn,
                deps=tuple(dict.fromkeys(t.deps)),
                priority=int(t.priority),
                max_retries=max(0, int(t.max_retries)),
            )
        self.max_workers = max(1, int(max_workers))
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path is not None else None
        self._validate_graph()

    def _validate_graph(self) -> list[str]:
        """Validate dependency references and return deterministic topological order."""
        indegree: dict[str, int] = {tid: 0 for tid in self.tasks}
        dependents: dict[str, list[str]] = {tid: [] for tid in self.tasks}

        for tid, task in self.tasks.items():
            for dep in task.deps:
                if dep not in self.tasks:
                    raise MissingDependencyError(f"Task {tid!r} depends on unknown task {dep!r}.")
                if dep == tid:
                    raise CycleDetectedError(f"Self-cycle detected on task {tid!r}.")
                indegree[tid] += 1
                dependents[dep].append(tid)

        heap: list[tuple[int, str]] = [
            (-self.tasks[tid].priority, tid) for tid, deg in indegree.items() if deg == 0
        ]
        heapq.heapify(heap)
        order: list[str] = []

        while heap:
            _neg_p, tid = heapq.heappop(heap)
            order.append(tid)
            for nxt in dependents[tid]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    heapq.heappush(heap, (-self.tasks[nxt].priority, nxt))

        if len(order) != len(self.tasks):
            remaining = sorted(set(self.tasks) - set(order))
            raise CycleDetectedError(f"Dependency cycle detected involving: {remaining}")
        return order

    def topological_order(self) -> list[str]:
        return self._validate_graph()

    def _load_checkpoint(self) -> dict[str, Any]:
        if self.checkpoint_path is None or not self.checkpoint_path.is_file():
            return {}
        try:
            raw = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_checkpoint(self, results: dict[str, DagResult]) -> None:
        if self.checkpoint_path is None:
            return
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "completed": {
                tid: {"status": r.status, "attempts": r.attempts, "elapsed_ms": r.elapsed_ms}
                for tid, r in results.items()
                if r.status == "done"
            }
        }
        tmp = self.checkpoint_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.checkpoint_path)

    def run(self, *, resume: bool = False) -> dict[str, DagResult]:
        """Execute all tasks respecting deps, priority queue, retry budgets, and fan-out."""
        lock = threading.Lock()
        results: dict[str, DagResult] = {}
        remaining_deps: dict[str, int] = {tid: len(t.deps) for tid, t in self.tasks.items()}
        dependents: dict[str, list[str]] = {tid: [] for tid in self.tasks}
        for tid, task in self.tasks.items():
            for dep in task.deps:
                dependents[dep].append(tid)

        checkpoint = self._load_checkpoint() if resume else {}
        completed_raw = checkpoint.get("completed")
        completed_ckpt: dict[str, Any] = completed_raw if isinstance(completed_raw, dict) else {}
        for tid, meta in completed_ckpt.items():
            if tid in self.tasks and isinstance(meta, dict) and meta.get("status") == "done":
                results[tid] = DagResult(
                    status="done",
                    attempts=int(meta.get("attempts") or 0),
                    elapsed_ms=float(meta.get("elapsed_ms") or 0.0),
                    from_checkpoint=True,
                )
                for nxt in dependents[tid]:
                    remaining_deps[nxt] -= 1

        ready_heap: list[tuple[int, str]] = [
            (-self.tasks[tid].priority, tid)
            for tid, deg in remaining_deps.items()
            if deg == 0 and tid not in results
        ]
        heapq.heapify(ready_heap)

        def _exec_one(task: DagTask) -> DagResult:
            with lock:
                dep_vals = {d: results[d].value for d in task.deps if d in results}
            t0 = time.perf_counter_ns()
            last_err: str | None = None
            for attempt in range(1, task.max_retries + 2):
                try:
                    val = task.fn(dep_vals)
                    dt_ms = round((time.perf_counter_ns() - t0) / 1_000_000.0, 3)
                    return DagResult(status="done", attempts=attempt, value=val, elapsed_ms=dt_ms)
                except Exception as exc:
                    last_err = f"{type(exc).__name__}: {exc}"
            dt_ms = round((time.perf_counter_ns() - t0) / 1_000_000.0, 3)
            return DagResult(status="failed", attempts=task.max_retries + 1, error=last_err, elapsed_ms=dt_ms)

        def _mark_downstream_skipped(failed_id: str) -> None:
            stack = list(dependents[failed_id])
            while stack:
                nxt = stack.pop()
                if nxt not in results:
                    results[nxt] = DagResult(status="skipped_dependency", error=f"dependency failed: {failed_id}")
                    stack.extend(dependents[nxt])

        in_flight: dict[concurrent.futures.Future[DagResult], str] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            while ready_heap or in_flight:
                while ready_heap and len(in_flight) < self.max_workers:
                    _neg_p, tid = heapq.heappop(ready_heap)
                    if tid in results:
                        continue
                    fut = pool.submit(_exec_one, self.tasks[tid])
                    in_flight[fut] = tid

                if not in_flight:
                    break

                done_futs, _ = concurrent.futures.wait(
                    in_flight.keys(),
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                for fut in done_futs:
                    tid = in_flight.pop(fut)
                    res = fut.result()
                    with lock:
                        results[tid] = res
                        if res.status == "done":
                            for nxt in dependents[tid]:
                                remaining_deps[nxt] -= 1
                                if remaining_deps[nxt] == 0 and nxt not in results:
                                    heapq.heappush(ready_heap, (-self.tasks[nxt].priority, nxt))
                        else:
                            _mark_downstream_skipped(tid)
                self._save_checkpoint(results)

        return results
