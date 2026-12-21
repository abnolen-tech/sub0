"""Worker benchmark tournament for Sub0 ($0.00 local and cloud workers)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import InMemoryRunner
from google.genai import types

from sub0.agent import (
    DEFAULT_WORKER_NUM_RETRIES,
    DEFAULT_WORKER_TIMEOUT_SECONDS,
    create_qwen4_local_worker,
    ensure_loopback_no_proxy,
    is_ollama_reachable,
    is_qwen4_reachable,
)
from sub0.config import Sub0Config
from sub0.verify import verify_output_text

DEFAULT_BENCH_PATH = Path(".sub0") / "bench_latest.json"


@dataclass(frozen=True)
class BenchCase:
    """A single compact prompt evaluated with deterministic verification."""

    name: str
    prompt: str
    require_code_block: bool = True


DEFAULT_BENCH_CASES: tuple[BenchCase, ...] = (
    BenchCase(
        name="python-syntax",
        prompt=(
            "Write a concise Python 3.12 function `find_dupes(items: list[str]) -> list[str]` "
            "returning sorted duplicates inside a ```python fenced code block."
        ),
    ),
    BenchCase(
        name="json-contract",
        prompt=(
            "Return ONLY a valid JSON object with keys `engine`, `cost_usd` (0), and `safe` (true) "
            "inside a ```json fenced code block."
        ),
    ),
    BenchCase(
        name="ps-readonly",
        prompt=(
            "Write a 3-line read-only PowerShell DNS check using Resolve-DnsName inside a "
            "```powershell fenced code block. Do not include destructive commands."
        ),
    ),
)


@dataclass(frozen=True)
class BenchWorkerSpec:
    """Candidate worker participating in a Sub0 benchmark tournament."""

    name: str
    model: str
    available: bool
    reason: str
    is_local: bool


@dataclass(frozen=True)
class BenchResult:
    """Measured result for one worker running one benchmark case."""

    worker: str
    model: str
    case: str
    status: str
    latency_ms: int
    verify_passed: bool
    output_chars: int
    error: str | None = None


def discover_bench_workers(
    config: Sub0Config,
    *,
    env: Mapping[str, str] | None = None,
    check_health: bool = True,
    qwen4_probe: Callable[[str], bool] | None = None,
    ollama_probe: Callable[[str], bool] | None = None,
) -> list[BenchWorkerSpec]:
    """Inspect configured $0.00 workers and report availability without cloud calls."""
    source_env = os.environ if env is None else env
    specs: list[BenchWorkerSpec] = []

    if config.include_qwen4 and config.qwen4_model:
        q_ok = True
        reason = "configured"
        if check_health:
            probe = qwen4_probe or is_qwen4_reachable
            q_ok = probe(config.qwen4_api_base)
            reason = "reachable" if q_ok else "unreachable"
        specs.append(
            BenchWorkerSpec(
                name="qwen4_local_worker",
                model=config.qwen4_model,
                available=q_ok,
                reason=reason,
                is_local=True,
            )
        )

    if config.include_ollama and config.ollama_model:
        o_ok = True
        reason = "configured"
        if check_health:
            probe = ollama_probe or is_ollama_reachable
            o_ok = probe(config.ollama_base_url)
            reason = "reachable" if o_ok else "unreachable"
        specs.append(
            BenchWorkerSpec(
                name="ollama_local_worker",
                model=config.ollama_model,
                available=o_ok,
                reason=reason,
                is_local=True,
            )
        )

    groq_ready = bool(source_env.get("GROQ_API_KEY"))
    specs.append(
        BenchWorkerSpec(
            name="groq_fast_worker",
            model=config.groq_model,
            available=groq_ready,
            reason="api_key_set" if groq_ready else "missing_GROQ_API_KEY",
            is_local=False,
        )
    )

    or_ready = bool(source_env.get("OPENROUTER_API_KEY"))
    specs.append(
        BenchWorkerSpec(
            name="openrouter_free_worker",
            model=config.openrouter_model,
            available=or_ready,
            reason="api_key_set" if or_ready else "missing_OPENROUTER_API_KEY",
            is_local=False,
        )
    )
    return specs


def _build_worker_agent(spec: BenchWorkerSpec, config: Sub0Config) -> LlmAgent:
    if spec.name == "qwen4_local_worker":
        return create_qwen4_local_worker(config)
    if spec.name == "ollama_local_worker":
        ensure_loopback_no_proxy()
        return LlmAgent(
            name=spec.name,
            model=LiteLlm(
                model=spec.model,
                api_base=config.ollama_base_url,
                timeout=DEFAULT_WORKER_TIMEOUT_SECONDS,
            ),
            description="Local Ollama benchmark worker.",
            instruction="Respond concisely and directly with the requested code block.",
        )
    return LlmAgent(
        name=spec.name,
        model=LiteLlm(
            model=spec.model,
            timeout=DEFAULT_WORKER_TIMEOUT_SECONDS,
            num_retries=DEFAULT_WORKER_NUM_RETRIES,
        ),
        description=f"Cloud benchmark worker ({spec.name}).",
        instruction="Respond concisely and directly with the requested code block.",
    )


async def _run_agent_prompt(agent: LlmAgent, prompt: str) -> str:
    runner = InMemoryRunner(agent=agent, app_name="sub0-bench")
    session = await runner.session_service.create_session(
        app_name="sub0-bench",
        user_id="bench-user",
    )
    content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    chunks: list[str] = []
    async for event in runner.run_async(
        user_id="bench-user",
        session_id=session.id,
        new_message=content,
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if getattr(part, "text", None):
                    chunks.append(part.text)
    return "".join(chunks)


def format_bench_table(
    specs: Sequence[BenchWorkerSpec],
    results: Sequence[BenchResult],
    *,
    dry_run: bool = False,
) -> str:
    """Format benchmark worker availability or scored results as a concise table."""
    if dry_run:
        lines = [
            "Sub0 Benchmark Tournament (dry-run)",
            "-----------------------------------",
            f"{'Worker':<24} {'Model':<28} {'Status':<12} {'Reason'}",
            f"{'-' * 24} {'-' * 28} {'-' * 12} {'-' * 18}",
        ]
        for s in specs:
            status = "ready" if s.available else "skipped"
            lines.append(f"{s.name:<24} {s.model:<28} {status:<12} {s.reason}")
        return "\n".join(lines)

    lines = [
        "Sub0 Benchmark Results",
        "----------------------",
        f"{'Worker':<24} {'Case':<16} {'Status':<8} {'Latency':>9} {'Verify':>8}",
        f"{'-' * 24} {'-' * 16} {'-' * 8} {'-' * 9} {'-' * 8}",
    ]
    for r in results:
        verify_label = "PASS" if r.verify_passed else "FAIL"
        lines.append(
            f"{r.worker:<24} {r.case:<16} {r.status:<8} {r.latency_ms:>7}ms {verify_label:>8}"
        )
    return "\n".join(lines)


def run_benchmark(
    config: Sub0Config,
    *,
    cases: Sequence[BenchCase] | None = None,
    dry_run: bool = False,
    private_only: bool = False,
    env: Mapping[str, str] | None = None,
    save_path: Path | None = None,
    runner_fn: Callable[[BenchWorkerSpec, BenchCase], Awaitable[str]] | None = None,
    qwen4_probe: Callable[[str], bool] | None = None,
    ollama_probe: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Run (or dry-run) the Sub0 worker benchmark tournament and optionally persist results."""
    active_cases = list(cases or DEFAULT_BENCH_CASES)
    specs = discover_bench_workers(
        config,
        env=env,
        check_health=not dry_run,
        qwen4_probe=qwen4_probe,
        ollama_probe=ollama_probe,
    )
    if private_only:
        specs = [s for s in specs if s.is_local]

    if dry_run:
        return {
            "mode": "dry-run",
            "cases": [c.name for c in active_cases],
            "workers": [asdict(s) for s in specs],
            "results": [],
            "table": format_bench_table(specs, [], dry_run=True),
        }

    results: list[BenchResult] = []
    for spec in specs:
        if not spec.available:
            continue
        agent = None if runner_fn is not None else _build_worker_agent(spec, config)
        for case in active_cases:
            t0 = time.monotonic()
            try:
                if runner_fn is not None:
                    text = asyncio.run(runner_fn(spec, case))
                else:
                    assert agent is not None
                    text = asyncio.run(_run_agent_prompt(agent, case.prompt))
                latency_ms = int((time.monotonic() - t0) * 1000)
                report = verify_output_text(text)
                verify_ok = report.passed and (
                    not case.require_code_block or report.blocks_checked > 0
                )
                results.append(
                    BenchResult(
                        worker=spec.name,
                        model=spec.model,
                        case=case.name,
                        status="ok",
                        latency_ms=latency_ms,
                        verify_passed=verify_ok,
                        output_chars=len(text),
                    )
                )
            except Exception as exc:
                latency_ms = int((time.monotonic() - t0) * 1000)
                results.append(
                    BenchResult(
                        worker=spec.name,
                        model=spec.model,
                        case=case.name,
                        status="error",
                        latency_ms=latency_ms,
                        verify_passed=False,
                        output_chars=0,
                        error=f"{type(exc).__name__}: {exc}"[:200],
                    )
                )

    payload: dict[str, Any] = {
        "mode": "live",
        "cases": [c.name for c in active_cases],
        "workers": [asdict(s) for s in specs],
        "results": [asdict(r) for r in results],
        "table": format_bench_table(specs, results, dry_run=False),
    }

    target_path = save_path or DEFAULT_BENCH_PATH
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload
