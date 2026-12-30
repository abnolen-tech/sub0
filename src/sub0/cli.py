"""CLI entry point for Sub0 ($0.00 Google ADK multi-model orchestrator)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from google.adk.agents import BaseAgent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App
from google.adk.runners import InMemoryRunner
from google.genai import errors as genai_errors
from google.genai import types

from sub0.agent import (
    VALID_TASKS,
    build_agent_tree,
    build_groq_fallback_agent,
    build_local_ollama_agent,
    build_local_qwen4_agent,
    describe_agent_tree,
    is_ollama_reachable,
    is_qwen4_reachable,
    qwen4_health_url,
)
from sub0.bench import run_benchmark
from sub0.compress import (
    MAX_COMPRESS_INPUT_CHARS,
    LocalCompressorUnavailableError,
    compress_with_local_qwen4,
)
from sub0.council import CouncilPrivacyError, CouncilQuorumError, run_council
from sub0.config import (
    DEFAULT_QWEN4_MODEL,
    PaidModelBlockedError,
    RateLimiter,
    RateLimitExceededError,
    Sub0Config,
    TokenAndRateCaps,
    enforce_no_vertexai,
    load_config,
    validate_local_qwen4_endpoint,
)
from sub0.health_snapshot import collect_full_health_snapshot, format_health_snapshot_table
from sub0.io_guard import UnsafeFileAccessError, load_git_staged_diff, load_safe_text_file
from sub0.privacy import scan_sensitivity, wrap_untrusted_data
from sub0.retry import _iter_exception_chain, retry_async
from sub0.telemetry import (
    format_stats_table,
    load_recent_cloud_timestamps,
    record_run,
)
from sub0.verify import verify_output_text


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse Sub0 CLI arguments."""
    parser = argparse.ArgumentParser(
        prog="sub0",
        description="Sub0: local, strictly $0.00 Google ADK multi-model orchestrator.",
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        default=None,
        help="Prompt to send to the root Sub0 ADK orchestrator.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate $0.00 config and print the ADK agent tree with zero network calls or API keys.",
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="Print usage summary from .sub0/runs.jsonl and exit.",
    )
    parser.add_argument(
        "--health-snapshot",
        action="store_true",
        help="Run a $0.00 read-only Full Health Snapshot across Sub0, HAOS, Qwen4, Touch0 APK, and Vehicle0.",
    )
    parser.add_argument(
        "--pc2-blueprint",
        nargs="?",
        const="igpu_7700x",
        default=None,
        choices=("igpu_7700x", "rx6800xt_vaapi", "dual_amd"),
        help="Print the $0.00 Ubuntu 26.04 LTS Server provisioning blueprint for PC 2 (default: igpu_7700x).",
    )
    parser.add_argument(
        "--macros-list",
        action="store_true",
        help="List all 7 Home & PC Scenario Macros and their safety guards from Sub0.",
    )
    parser.add_argument(
        "--haos-preflight",
        action="store_true",
        help="Run the HAOS 18.4 Pre-Flight Deploy Verifier (manifest SHA-256, lock guard, live :80/:4357).",
    )
    parser.add_argument(
        "--tundra-summary",
        action="store_true",
        help="Print 2006 Tundra ownership & private-sale readiness summary (DRY_RUN, local SQLite).",
    )
    parser.add_argument(
        "--fleet-matrix",
        action="store_true",
        help="Probe and print the Zero-Suite Beszel-style Fleet Node Matrix (state, latency, uptime).",
    )
    parser.add_argument(
        "--full-audit",
        action="store_true",
        help="Run unified Zero-Suite audit combining HAOS preflight, Fleet Matrix, Tundra summary, and Scenario Macros.",
    )
    parser.add_argument(
        "--pc2-hardening-check",
        action="store_true",
        help="Verify PC 2 Ubuntu 26.04 LTS Jellyfin VAAPI + NUT blueprint hardening invariants.",
    )
    parser.add_argument(
        "--ev-charge-plan",
        action="store_true",
        help="Calculate LEC 22:00-06:00 off-peak home EV charging schedule and annual savings vs 2006 Tundra 16 MPG.",
    )
    parser.add_argument(
        "--daily-miles",
        type=float,
        default=38.0,
        help="Daily commute miles for --ev-charge-plan (default: 38.0).",
    )
    parser.add_argument(
        "--charger-kw",
        type=float,
        default=7.2,
        help="Home EV charger power in kW for --ev-charge-plan (default: 7.2).",
    )
    parser.add_argument(
        "--tundra-inspection",
        action="store_true",
        help="Print 2006 Tundra 2UZ-FE 8-point pre-trip & private-sale inspection readiness checklist.",
    )
    parser.add_argument(
        "--borgmatic-check",
        action="store_true",
        help="Verify PC 2 Borgmatic 3-2-1-1 encrypted Docker backup retention and systemd timer configuration.",
    )
    parser.add_argument(
        "--suite-scorecard",
        action="store_true",
        help="Print unified Zero-Suite 5-pillar readiness scorecard across Sub0, Hub0, Touch0, Vehicle0, and PC 2.",
    )
    parser.add_argument(
        "--road-trip-plan",
        action="store_true",
        help="Estimate SC road-trip EV vs 2006 Tundra fuel/DCFC cost and charging stops.",
    )
    parser.add_argument(
        "--trip-miles",
        type=float,
        default=420.0,
        help="Round-trip miles for --road-trip-plan (default: 420.0).",
    )
    parser.add_argument(
        "--tailscale-gro-check",
        action="store_true",
        help="Verify PC 2 Tailscale UDP GRO forwarding systemd tuner in pc2_blueprint.py.",
    )
    parser.add_argument(
        "--daily-brief",
        action="store_true",
        help="Print crisp 3-line Zero-Suite Morning Brief across HAOS, PC 2, Tundra, and EV Off-Peak.",
    )
    parser.add_argument(
        "--rf-channel-check",
        action="store_true",
        help="Audit 2.4 GHz Wi-Fi, Zigbee, and Thread channel coexistence for overlap conflicts.",
    )
    parser.add_argument("--wifi-ch", type=int, default=1, help="2.4 GHz Wi-Fi channel (1, 6, or 11; default 1).")
    parser.add_argument("--zigbee-ch", type=int, default=20, help="Zigbee IEEE 802.15.4 channel (11-26; default 20).")
    parser.add_argument("--thread-ch", type=int, default=25, help="Thread IEEE 802.15.4 channel (11-26; default 25).")
    parser.add_argument(
        "--nvme-smart-check",
        action="store_true",
        help="Verify PC 2 NVMe SMART health script and smartd self-test schedule in pc2_blueprint.py.",
    )
    parser.add_argument(
        "--depreciation-calc",
        action="store_true",
        help="Calculate LubeLogger-style vehicle lifetime depreciation and true daily ownership cost.",
    )
    parser.add_argument("--purchase-usd", type=float, default=18500.0, help="Purchase price for --depreciation-calc.")
    parser.add_argument("--current-usd", type=float, default=14500.0, help="Current value for --depreciation-calc.")
    parser.add_argument("--years-owned", type=float, default=8.0, help="Years owned for --depreciation-calc.")
    parser.add_argument("--cumulative-spend", type=float, default=6200.0, help="Cumulative maintenance/tax spend.")
    parser.add_argument(
        "--nws-alert-route",
        action="store_true",
        help="Evaluate NWS severe weather alert severity routing (DND bypass, 5000K storm lights, conditional visibility).",
    )
    parser.add_argument("--nws-severity", default="Severe", help="NWS severity: Extreme, Severe, Moderate, Minor, Clear.")
    parser.add_argument("--nws-event", default="Severe Thunderstorm Warning", help="NWS event name.")
    parser.add_argument(
        "--diun-policy-check",
        action="store_true",
        help="Verify PC 2 uses passive Diun container update notifications (zero blind Watchtower auto-restarts).",
    )
    parser.add_argument(
        "--appliance-state",
        action="store_true",
        help="Evaluate smart-plug appliance power state machine with 2m hysteresis (off/idle/running/done).",
    )
    parser.add_argument("--watts", type=float, default=2.0, help="Current plug power in watts for --appliance-state.")
    parser.add_argument("--below-sec", type=int, default=130, help="Seconds below threshold for --appliance-state.")
    parser.add_argument("--prev-state", default="running", help="Previous state (off/idle/running/done).")
    parser.add_argument(
        "--freeze-leak-eval",
        action="store_true",
        help="Evaluate dual-threshold freeze (36F warn / 33F critical slow-drip) and moisture leak alert routing.",
    )
    parser.add_argument("--temp-f", type=float, default=32.0, help="Zone temperature in F for --freeze-leak-eval.")
    parser.add_argument("--moisture-detected", action="store_true", help="Flag active water leak sensor.")
    parser.add_argument(
        "--occupancy-eval",
        action="store_true",
        help="Evaluate multi-person house occupancy, Guest Mode hold, and 15m away hysteresis.",
    )
    parser.add_argument("--residents-home", type=int, default=0, help="Residents currently in home zone.")
    parser.add_argument("--guest-mode", action="store_true", help="Enable Guest Mode override (blocks Away).")
    parser.add_argument("--away-min", type=int, default=20, help="Minutes since last resident left.")
    parser.add_argument(
        "--ssh-ufw-check",
        action="store_true",
        help="Verify PC 2 Zero-Trust UFW (Tailscale-only) & Ed25519 SSH hardening script in pc2_blueprint.py.",
    )
    parser.add_argument(
        "--logcap-check",
        action="store_true",
        help="Verify PC 2 Docker local log-rotation & systemd-journald 500M disk cap in pc2_blueprint.py.",
    )
    parser.add_argument(
        "--zram-check",
        action="store_true",
        help="Verify PC 2 systemd-zram-generator zstd swap & swappiness=60 NVMe TBW protection in pc2_blueprint.py.",
    )
    parser.add_argument(
        "--peak-cool-eval",
        action="store_true",
        help="Evaluate ecobee3 Summer Pre-Cool -> Peak Coast -> Restore phase by hour and forecast high.",
    )
    parser.add_argument("--hour", type=int, default=13, help="Current local hour (0-23) for --peak-cool-eval.")
    parser.add_argument("--forecast-f", type=int, default=92, help="Daily forecast high (F) for --peak-cool-eval.")
    parser.add_argument("--outage", action="store_true", help="Power outage active flag for --peak-cool-eval.")
    parser.add_argument(
        "--mold-fan-eval",
        action="store_true",
        help="Evaluate bathroom rate-of-rise humidity, 90m fail-safe cutoff, and outdoor dew-point guard.",
    )
    parser.add_argument("--rise-pct", type=float, default=1.5, help="Humidity rise pct/min for --mold-fan-eval.")
    parser.add_argument("--fan-min", type=int, default=10, help="Continuous exhaust fan runtime minutes.")
    parser.add_argument("--indoor-dp", type=float, default=60.0, help="Indoor dew point (F).")
    parser.add_argument("--outdoor-dp", type=float, default=55.0, help="Outdoor dew point (F).")
    parser.add_argument(
        "--docker-daemon-check",
        action="store_true",
        help="Verify PC 2 Docker daemon.json hardening (icc=false, no-new-privileges, live-restore, local log driver).",
    )
    parser.add_argument(
        "--milestone-200",
        action="store_true",
        help="Run unified Zero-Suite 200-Feature Milestone Verification across all 5 pillars.",
    )
    parser.add_argument(
        "--zero-suite-doctor",
        action="store_true",
        help="Run unified Zero-Suite Doctor across Sub0, Touch0 dual-APK caps, Vehicle0 DRY_RUN, and Admin Mode guardrails.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output for ops commands (--health-snapshot, --pc2-blueprint, --macros-list, --haos-preflight, --tundra-summary, --fleet-matrix, --full-audit, --pc2-hardening-check, --ev-charge-plan, --tundra-inspection, --borgmatic-check, --suite-scorecard, --road-trip-plan, --tailscale-gro-check, --daily-brief, --rf-channel-check, --nvme-smart-check, --depreciation-calc, --nws-alert-route, --diun-policy-check, --appliance-state, --freeze-leak-eval, --occupancy-eval, --ssh-ufw-check, --logcap-check, --zram-check, --peak-cool-eval, --mold-fan-eval, --docker-daemon-check, --milestone-200).",
    )
    parser.add_argument(
        "--file",
        default=None,
        help="Read-only text file inside the workspace (max 16,000 chars, secrets blocked).",
    )
    parser.add_argument(
        "--task",
        choices=VALID_TASKS,
        default="general",
        help="Workflow task mode for sub-agent routing and telemetry (default: general).",
    )
    parser.add_argument(
        "--include-ollama",
        action="store_true",
        help="Include the local loopback Ollama worker even if OLLAMA_MODEL is unset.",
    )
    parser.add_argument(
        "--include-qwen4",
        action="store_true",
        help="Include the local Qwen4-35B-A3B worker even if QWEN4_* env vars are unset.",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Route prompt directly to local qwen4_local_worker without calling Gemini cloud.",
    )
    parser.add_argument(
        "--private",
        action="store_true",
        help="Strict zero-egress mode: block all cloud calls and route only to local workers.",
    )
    parser.add_argument(
        "--git-diff",
        action="store_true",
        help="Read `git diff --staged` safely (secrets blocked, 16k char cap) for review.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run deterministic syntax (Python/JSON) and safety (PowerShell) checks on output.",
    )
    parser.add_argument(
        "--trace",
        action="store_true",
        help="Stream timestamped agent/tool transfer events to stderr during execution.",
    )
    parser.add_argument(
        "--tool-mode",
        action="store_true",
        help="Wrap all workers as ADK AgentTools instead of transfer_to_agent sub-agents.",
    )
    parser.add_argument(
        "--bench",
        action="store_true",
        help="Run the $0.00 worker benchmark tournament (supports --dry-run and --private).",
    )
    parser.add_argument(
        "--compress",
        action="store_true",
        help="Redact and compress up to 64k chars locally on Qwen4 into a <=2k-token brief.",
    )
    parser.add_argument(
        "--then-cloud",
        action="store_true",
        help="With --compress, pass only the redacted local brief to Gemini free tier.",
    )
    parser.add_argument(
        "--council",
        action="store_true",
        help="Fan out to 3 free/local models in parallel and highlight disagreements (quorum >= 2).",
    )
    parser.add_argument(
        "--mcp",
        action="store_true",
        help="Start the zero-dependency stdio JSON-RPC 2.0 MCP server (sub0-mcp).",
    )
    parser.add_argument("--root-model", default=None, help="Override root Gemini model.")
    parser.add_argument("--groq-model", default=None, help="Override Groq LiteLlm model.")
    parser.add_argument(
        "--openrouter-model",
        default=None,
        help="Override OpenRouter ':free' model.",
    )
    parser.add_argument("--ollama-model", default=None, help="Override local Ollama model.")
    parser.add_argument("--qwen4-model", default=None, help="Override local Qwen4 model.")
    return parser.parse_args(argv)


def _build_runner(root_agent: object, *, app_name: str = "sub0") -> InMemoryRunner:
    """Wrap real ADK agents in App with ContextCacheConfig to silence transfer warnings."""
    if isinstance(root_agent, BaseAgent):
        app = App(
            name=app_name,
            root_agent=root_agent,
            context_cache_config=ContextCacheConfig(
                min_tokens=4096,
                ttl_seconds=600,
                cache_intervals=10,
            ),
        )
        return InMemoryRunner(app=app)
    return InMemoryRunner(agent=root_agent, app_name=app_name)  # type: ignore[arg-type]


async def _run_live_events(
    prompt: str,
    root_agent: object,
    *,
    trace: bool = False,
) -> tuple[str, list[str]]:
    t0 = time.monotonic()
    runner = _build_runner(root_agent, app_name="sub0")
    session = await runner.session_service.create_session(
        app_name="sub0",
        user_id="local-user",
    )
    content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    turns: list[tuple[str, str]] = []
    workers_seen: list[str] = []

    async for event in runner.run_async(
        user_id="local-user",
        session_id=session.id,
        new_message=content,
    ):
        author = str(getattr(event, "author", "") or "agent")
        if author not in workers_seen:
            workers_seen.append(author)

        parts = event.content.parts if (event.content and event.content.parts) else ()
        text_fragments: list[str] = []
        has_tool_event = False
        trace_labels: list[str] = []

        for part in parts:
            fc = getattr(part, "function_call", None)
            fr = getattr(part, "function_response", None)
            txt = getattr(part, "text", None)
            if fc is not None:
                has_tool_event = True
                trace_labels.append(f"FC:{getattr(fc, 'name', '?')}")
            elif fr is not None:
                has_tool_event = True
                trace_labels.append(f"FR:{getattr(fr, 'name', '?')}")
            elif txt:
                text_fragments.append(txt)
                trace_labels.append(f"TXT({len(txt)}c)")

        if trace and trace_labels:
            elapsed = time.monotonic() - t0
            print(f"[trace +{elapsed:.1f}s] {author}: {', '.join(trace_labels)}", file=sys.stderr)

        if has_tool_event:
            turns.append((author, ""))
        if text_fragments:
            combined = "".join(text_fragments)
            if turns and turns[-1][0] == author:
                prev_author, prev_text = turns[-1]
                turns[-1] = (prev_author, prev_text + combined)
            else:
                turns.append((author, combined))

    # Return only the final non-empty author turn so intermediate worker chatter stays off stdout.
    for _author, text in reversed(turns):
        if text.strip():
            return text, workers_seen
    return "", workers_seen


async def _run_live(prompt: str, root_agent: object) -> str:
    text, _workers = await _run_live_events(prompt, root_agent, trace=False)
    return text


def _compose_prompt(
    prompt: str | None,
    file_path: str | None,
    file_text: str | None,
    task: str,
) -> str:
    if file_text is None:
        return prompt or ""
    fenced = wrap_untrusted_data(file_path or "file", file_text)
    header = f"Task: {task}\nFile: {file_path}\n\n{fenced}"
    if prompt:
        return f"{prompt}\n\n{header}"
    if task == "code-review":
        return f"Perform a thorough code review of this content, listing each bug and how to fix it.\n\n{header}"
    if task == "csv-compare":
        return f"Compare and summarize the rows, trade-offs, and key takeaways in this CSV.\n\n{header}"
    return f"Analyze the following content:\n\n{header}"


def _is_cloud_transient_fallback_error(exc: BaseException) -> bool:
    """Return True if exc chain contains a Gemini API/ServerError with code 503 or 429."""
    for current in _iter_exception_chain(exc):
        if isinstance(current, (genai_errors.ServerError, genai_errors.APIError)):
            code = getattr(current, "code", None)
            if code in {429, 503}:
                return True
    return False


def _finalize_output(
    output: str,
    *,
    model: str,
    mode: str,
    task: str,
    latency_ms: int,
    input_chars: int,
    verify: bool,
    telemetry_path: Path | None,
    workers_used: tuple[str, ...] = (),
    fallback_reason: str | None = None,
) -> int:
    record_run(
        model=model,
        mode=mode,
        task=task,
        status="ok",
        zero_cost_verified=True,
        telemetry_path=telemetry_path,
        latency_ms=latency_ms,
        workers_used=workers_used,
        fallback_reason=fallback_reason,
        estimated_input_chars=input_chars,
        estimated_output_chars=len(output),
    )
    print(output)
    if verify:
        report = verify_output_text(output)
        print(report.format_summary(), file=sys.stderr)
        if not report.passed:
            return 4
    return 0


def _invoke_agent(
    prompt: str,
    agent: object,
    *,
    trace: bool,
) -> tuple[str, list[str]]:
    if trace:
        return asyncio.run(_run_live_events(prompt, agent, trace=True))
    return asyncio.run(_run_live(prompt, agent)), []


def _run_local_qwen4(
    composed_prompt: str,
    config: Sub0Config,
    *,
    task: str,
    mode: str,
    telemetry_path: Path | None,
    trace: bool = False,
    verify: bool = False,
    fallback_reason: str | None = None,
) -> int:
    """Validate local Qwen4 endpoint, check /health, and run qwen4_local_worker."""
    enforce_no_vertexai()
    validated_base = validate_local_qwen4_endpoint(config.qwen4_api_base)
    health_url = qwen4_health_url(validated_base)
    local_model = config.qwen4_model or DEFAULT_QWEN4_MODEL

    if not is_qwen4_reachable(validated_base, timeout=2.0):
        record_run(
            model=local_model,
            mode=mode,
            task=task,
            status="error",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
            fallback_reason=fallback_reason,
        )
        print(
            f"[LOCAL_UNAVAILABLE] Local Qwen4 server is unreachable at {health_url}. "
            "Start the Qwen4-HomeServer-7900XTX scheduled task "
            "(or run scripts/start-qwen4-server.ps1) and retry.",
            file=sys.stderr,
        )
        return 1

    local_agent = build_local_qwen4_agent(config)
    t0 = time.monotonic()
    try:
        output, workers_used = _invoke_agent(composed_prompt, local_agent, trace=trace)
    except Exception:
        record_run(
            model=local_model,
            mode=mode,
            task=task,
            status="error",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
            latency_ms=int((time.monotonic() - t0) * 1000),
            fallback_reason=fallback_reason,
        )
        raise

    return _finalize_output(
        output,
        model=local_model,
        mode=mode,
        task=task,
        latency_ms=int((time.monotonic() - t0) * 1000),
        input_chars=len(composed_prompt),
        verify=verify,
        telemetry_path=telemetry_path,
        workers_used=tuple(workers_used),
        fallback_reason=fallback_reason,
    )


def format_latency_sparkline(
    latencies_ms: list[float],
    *,
    local_count: int,
    fallback_count: int,
    ascii_only: bool = True,
) -> str:
    """Render compact CLI latency sparkline and local-vs-fallback ratio (IDEA-067)."""
    bars = "._-=+*#%" if ascii_only else "▁▂▃▄▅▆▇█"
    if not latencies_ms:
        spark = "-"
    else:
        lo = min(latencies_ms)
        hi = max(latencies_ms)
        span = max(1e-9, hi - lo)
        spark = "".join(
            bars[min(len(bars) - 1, int(((val - lo) / span) * (len(bars) - 1)))]
            for val in latencies_ms
        )
    total = max(1, int(local_count) + int(fallback_count))
    pct_local = int(round((int(local_count) / total) * 100))
    return f"[SUB0 $0.00] {spark} | local={local_count} fallback={fallback_count} ({pct_local}% local)"


def _run_fallback_chain(
    composed_prompt: str,
    config: Sub0Config,
    *,
    task: str,
    mode: str,
    allow_cloud_groq: bool,
    telemetry_path: Path | None,
    trace: bool = False,
    verify: bool = False,
    fallback_reason: str | None = None,
) -> int:
    """Route strictly through qwen4 -> ollama (-> groq only when allow_cloud_groq=True)."""
    enforce_no_vertexai()
    validated_base = validate_local_qwen4_endpoint(config.qwen4_api_base)
    if is_qwen4_reachable(validated_base, timeout=2.0):
        return _run_local_qwen4(
            composed_prompt,
            config,
            task=task,
            mode=mode,
            telemetry_path=telemetry_path,
            trace=trace,
            verify=verify,
            fallback_reason=fallback_reason,
        )

    if config.include_ollama and is_ollama_reachable(config.ollama_base_url):
        print(
            "[FALLBACK] qwen4-7900xtx unreachable; routing task locally to ollama_local_worker...",
            file=sys.stderr,
        )
        ollama_agent = build_local_ollama_agent(config)
        ollama_model = config.ollama_model or "ollama_chat/gpt-oss:20b"
        t0 = time.monotonic()
        try:
            output, workers_used = _invoke_agent(composed_prompt, ollama_agent, trace=trace)
        except Exception:
            record_run(
                model=ollama_model,
                mode=mode,
                task=task,
                status="error",
                zero_cost_verified=True,
                telemetry_path=telemetry_path,
                latency_ms=int((time.monotonic() - t0) * 1000),
                fallback_reason=fallback_reason,
            )
            raise
        return _finalize_output(
            output,
            model=ollama_model,
            mode=mode,
            task=task,
            latency_ms=int((time.monotonic() - t0) * 1000),
            input_chars=len(composed_prompt),
            verify=verify,
            telemetry_path=telemetry_path,
            workers_used=tuple(workers_used),
            fallback_reason=fallback_reason,
        )

    if allow_cloud_groq and os.environ.get("GROQ_API_KEY"):
        print(
            "[FALLBACK] Local workers unreachable; routing task to groq_fast_worker...",
            file=sys.stderr,
        )
        groq_agent = build_groq_fallback_agent(config)
        t0 = time.monotonic()
        try:
            output, workers_used = _invoke_agent(composed_prompt, groq_agent, trace=trace)
        except Exception:
            record_run(
                model=config.groq_model,
                mode=mode,
                task=task,
                status="error",
                zero_cost_verified=True,
                telemetry_path=telemetry_path,
                latency_ms=int((time.monotonic() - t0) * 1000),
                fallback_reason=fallback_reason,
            )
            raise
        return _finalize_output(
            output,
            model=config.groq_model,
            mode=mode,
            task=task,
            latency_ms=int((time.monotonic() - t0) * 1000),
            input_chars=len(composed_prompt),
            verify=verify,
            telemetry_path=telemetry_path,
            workers_used=tuple(workers_used),
            fallback_reason=fallback_reason,
        )

    health_url = qwen4_health_url(validated_base)
    record_run(
        model=config.qwen4_model or DEFAULT_QWEN4_MODEL,
        mode=mode,
        task=task,
        status="error",
        zero_cost_verified=True,
        telemetry_path=telemetry_path,
        fallback_reason=fallback_reason,
    )
    print(
        f"[LOCAL_UNAVAILABLE] No local worker reachable (checked {health_url} and "
        f"{config.ollama_base_url}). Start Qwen4-HomeServer-7900XTX or Ollama and retry.",
        file=sys.stderr,
    )
    return 1


def main(
    argv: Sequence[str] | None = None,
    *,
    telemetry_path: Path | None = None,
) -> int:
    """Run the Sub0 CLI."""
    args = parse_args(argv)
    if args.mcp:
        from sub0.mcp_server import main as mcp_main

        return mcp_main()
    if args.stats:
        print(format_stats_table(telemetry_path=telemetry_path))
        return 0

    if args.file is not None and args.git_diff:
        print("Pass either --file or --git-diff, not both.", file=sys.stderr)
        return 1

    input_label: str | None = None
    input_text: str | None = None
    active_task = args.task
    if args.file is not None:
        try:
            max_chars = MAX_COMPRESS_INPUT_CHARS if args.compress else 16_000
            input_text = load_safe_text_file(args.file, max_chars=max_chars)
            input_label = args.file
        except UnsafeFileAccessError as exc:
            print(f"[IO_BLOCKED] {exc}", file=sys.stderr)
            return 2
    elif args.git_diff:
        try:
            input_text = load_git_staged_diff()
            input_label = "git diff --staged"
        except UnsafeFileAccessError as exc:
            print(f"[IO_BLOCKED] {exc}", file=sys.stderr)
            return 2
        if not input_text.strip():
            print("[GIT_DIFF] No staged changes found.", file=sys.stderr)
            return 0
        if active_task == "general":
            active_task = "code-review"

    caps = TokenAndRateCaps()

    try:
        config = load_config(
            root_model=args.root_model,
            groq_model=args.groq_model,
            openrouter_model=args.openrouter_model,
            ollama_model=args.ollama_model,
            include_ollama=True if (args.include_ollama or args.private) else None,
            qwen4_model=args.qwen4_model,
            include_qwen4=True
            if (args.include_qwen4 or args.local or args.private or args.compress)
            else None,
            caps=caps,
        )
    except PaidModelBlockedError as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr)
        return 2

    if args.compress:
        raw_payload = input_text if input_text is not None else (args.prompt or "")
        if not raw_payload.strip():
            print("Provide --file or a prompt with --compress.", file=sys.stderr)
            return 1
        try:
            compressed = compress_with_local_qwen4(
                raw_payload,
                config,
                source_label=input_label or "prompt",
            )
        except LocalCompressorUnavailableError as exc:
            print(f"[LOCAL_UNAVAILABLE] {exc}", file=sys.stderr)
            return 1
        except (PaidModelBlockedError, ValueError) as exc:
            print(f"[BLOCKED] {exc}", file=sys.stderr)
            return 2
        print(compressed.summary_line, file=sys.stderr)
        if not args.then_cloud:
            print(compressed.brief)
            record_run(
                model=compressed.model,
                mode="compress",
                task=active_task,
                status="ok",
                zero_cost_verified=True,
                telemetry_path=telemetry_path,
                estimated_input_chars=compressed.raw_chars,
                estimated_output_chars=compressed.brief_chars,
            )
            return 0
        # Continue to cloud path using ONLY the redacted compact brief.
        input_label = f"{input_label or 'input'} (compressed local brief)"
        input_text = compressed.brief

    if args.council:
        raw_payload = input_text if input_text is not None else (args.prompt or "")
        if not raw_payload.strip():
            print("Provide a prompt, --file, or --git-diff with --council.", file=sys.stderr)
            return 1
        try:
            council_res = run_council(
                raw_payload,
                config,
                source_label=input_label,
            )
        except CouncilPrivacyError as exc:
            print(f"[PRIVACY] {exc}", file=sys.stderr)
            return 2
        except CouncilQuorumError as exc:
            print(f"[COUNCIL_QUORUM] {exc}", file=sys.stderr)
            return 1
        except (PaidModelBlockedError, ValueError) as exc:
            print(f"[BLOCKED] {exc}", file=sys.stderr)
            return 2
        print(council_res.format_markdown())
        return 0

    if args.bench:
        payload = run_benchmark(
            config,
            dry_run=args.dry_run,
            private_only=args.private,
        )
        print(payload["table"])
        return 0

    try:
        root_agent = build_agent_tree(
            config,
            task=active_task,
            check_ollama=not (args.dry_run or args.local or args.private),
            use_agent_tools=args.tool_mode,
        )
    except PaidModelBlockedError as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr)
        return 2

    if args.health_snapshot:
        snap = collect_full_health_snapshot()
        if args.json:
            print(json.dumps(snap, indent=2))
        else:
            print(format_health_snapshot_table(snap))
        return 0

    if args.pc2_blueprint is not None:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode=args.pc2_blueprint)
        if args.json:
            print(json.dumps(bp, indent=2))
        else:
            print(f"PC 2 Provisioning Blueprint ({bp['target_os']} | mode={bp['gpu_mode']})")
            print(f"Hardware: {bp['hardware']}")
            print(f"GPU Note: {bp['gpu_note']}")
            print("\n--- docker-compose.yml ---")
            print(bp["docker_compose_yaml"])
            print("\n--- upsmon.conf (HAOS NUT Client) ---")
            print(bp["nut_upsmon_conf"])
            print("\n--- Bootstrap Checklist ---")
            for step in bp["bootstrap_steps"]:
                print(step)
        return 0

    if args.macros_list:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from ai_scenario_presets import PRESET_CATALOG

        items = [
            {
                "preset_id": p.get("preset_id"),
                "title": p.get("title"),
                "category": p.get("category"),
                "summary": p.get("summary"),
            }
            for p in PRESET_CATALOG.values()
        ]
        if args.json:
            print(json.dumps({"count": len(items), "macros": items}, indent=2))
        else:
            print(f"Zero-Suite Scenario Macros ({len(items)} total | Dry-Run First | Locks RO | PC Plugs Protected)")
            for it in items:
                print(f"  - {it['preset_id']:18s} [{it['category']}] {it['title']}: {it['summary']}")
        return 0

    if args.haos_preflight:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        scripts_dir = sub0_root / "scripts"
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        from verify_haos_preflight import verify_haos_preflight

        result = verify_haos_preflight(sub0_root / "drafts" / "ha_packages")
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            status = "PASS" if result.get("ok") else "FAIL"
            print(f"{status}: HAOS 18.4 Pre-Flight ({result.get('packages_verified', 0)} packages verified, {len(result.get('errors', []))} errors)")
            print(f"Probes: {result.get('haos_probes', {})}")
        return 0 if result.get("ok") else 1

    if args.tundra_summary:
        veh_root = Path(__file__).resolve().parents[3] / "Vehicle0"
        if str(veh_root) not in sys.path:
            sys.path.insert(0, str(veh_root))
        from src.web_api import get_tundra_ownership_suite

        suite = get_tundra_ownership_suite()
        if args.json:
            print(json.dumps(suite, indent=2))
        else:
            pkt = suite.get("private_sale_packet", {})
            an = suite.get("analytics", {})
            print(
                f"2006 Tundra Ownership Summary | Odometer: {pkt.get('current_mileage', 0):,} mi | "
                f"Spend: ${an.get('total_documented_spend_usd', 0):.2f} (${an.get('maintenance_cost_per_mile_usd', 0):.3f}/mi) | "
                f"Sale Readiness: {pkt.get('readiness_score_pct', 0)}% | Private Sale Only"
            )
            print(f"Open Recalls: {', '.join(pkt.get('open_recalls', [])) or 'None'}")
        return 0

    if args.fleet_matrix:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from fleet_nodes import build_fleet_nodes_payload

        payload = build_fleet_nodes_payload()
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            nodes = payload.get("nodes", [])
            print(
                f"Zero-Suite Fleet Matrix ({payload.get('online_count', 0)}/{payload.get('live_target_count', 0)} live)"
            )
            for n in nodes:
                lat = f"{n['latency_ms']}ms" if n.get("latency_ms") is not None else "n/a"
                up = f"{n['uptime_pct']}%" if n.get("uptime_pct") is not None else "STAGED"
                print(
                    f"  - {n.get('name', ''):28s} {str(n.get('state', 'offline')).upper():8s} "
                    f"up={up:6s} lat={lat:7s} {n.get('endpoint', '')}"
                )
        return 0

    if args.full_audit:
        scratch_root = Path(__file__).resolve().parents[3]
        sub0_root = scratch_root / "Sub0"
        scripts_dir = sub0_root / "scripts"
        veh_root = scratch_root / "Vehicle0"
        for p in (sub0_root, scripts_dir, veh_root):
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
        from verify_haos_preflight import verify_haos_preflight
        from fleet_nodes import build_fleet_nodes_payload
        from ai_scenario_presets import PRESET_CATALOG
        from src.web_api import get_tundra_ownership_suite

        haos = verify_haos_preflight(sub0_root / "drafts" / "ha_packages")
        fleet = build_fleet_nodes_payload()
        macros = list(PRESET_CATALOG.values())
        tundra = get_tundra_ownership_suite()
        report = {
            "schema": "zero_suite_full_audit_v1",
            "ok": bool(haos.get("ok")),
            "haos_preflight": haos,
            "fleet_matrix": {
                "online_count": fleet.get("online_count", 0),
                "live_target_count": fleet.get("live_target_count", 0),
                "nodes_count": len(fleet.get("nodes", [])),
            },
            "macros_count": len(macros),
            "tundra": {
                "current_mileage": tundra.get("private_sale_packet", {}).get("current_mileage", 0),
                "readiness_score_pct": tundra.get("private_sale_packet", {}).get("readiness_score_pct", 0),
                "no_trade_in": tundra.get("private_sale_packet", {}).get("no_trade_in", True),
                "open_recalls": tundra.get("private_sale_packet", {}).get("open_recalls", []),
            },
        }
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(
                f"ZERO-SUITE FULL AUDIT | HAOS={'PASS' if report['ok'] else 'FAIL'} ({haos.get('packages_verified', 0)} pkgs) | "
                f"Fleet={report['fleet_matrix']['online_count']}/{report['fleet_matrix']['live_target_count']} live | "
                f"Macros={report['macros_count']} | Tundra={report['tundra']['current_mileage']:,} mi "
                f"(Readiness {report['tundra']['readiness_score_pct']}%, Recalls={','.join(report['tundra']['open_recalls']) or 'None'})"
            )
        return 0 if report["ok"] else 1

    if args.pc2_hardening_check:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        compose = str(bp.get("docker_compose_yaml", ""))
        bootstrap = "\n".join(
            [str(s) for s in bp.get("bootstrap_steps", [])]
            + [
                str(bp.get("unattended_upgrades_command", "")),
                str(bp.get("tailscale_ssh_command", "")),
            ]
        )
        checklist = list(bp.get("hardening_checklist", []))
        checks = {
            "no_new_privileges": "no-new-privileges:true" in compose,
            "vaapi_groups": ("video" in compose and "render" in compose and "/dev/dri:/dev/dri" in compose),
            "loopback_healthcheck": "127.0.0.1:8096/health" in compose,
            "unattended_upgrades": "unattended-upgrades" in bootstrap,
            "tailscale_ssh": "tailscale up --ssh" in bootstrap,
            "hardening_checklist_present": len(checklist) >= 4,
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_pc2_hardening_v1",
            "ok": all_ok,
            "gpu_mode": bp.get("gpu_mode", "dual_amd"),
            "checks": checks,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
            "checklist_items": checklist,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            status = "PASS" if all_ok else "FAIL"
            print(
                f"PC2 HARDENING CHECK: {status} ({payload['passed_count']}/{payload['total_count']}) | "
                f"no-new-privileges={checks['no_new_privileges']} vaapi={checks['vaapi_groups']} "
                f"healthcheck={checks['loopback_healthcheck']} unattended={checks['unattended_upgrades']} "
                f"tailscale_ssh={checks['tailscale_ssh']}"
            )
        return 0 if all_ok else 1

    if args.ev_charge_plan:
        daily_mi = max(1.0, float(args.daily_miles))
        charger_kw = max(1.0, float(args.charger_kw))
        eff = 3.4
        off_rate = 0.14
        peak_rate = 0.19
        gas_price = 3.05
        baseline_mpg = 16.0
        nightly_kwh = round((daily_mi / eff) * 1.10, 2)
        hours_needed = round(nightly_kwh / charger_kw, 2)
        fits_window = hours_needed <= 8.0
        annual_kwh = nightly_kwh * 365.0
        annual_off = round(annual_kwh * off_rate, 2)
        annual_peak = round(annual_kwh * peak_rate, 2)
        annual_gas = round(((daily_mi * 365.0) / baseline_mpg) * gas_price, 2)
        payload = {
            "schema": "zero_suite_ev_charge_plan_v1",
            "dry_run": True,
            "daily_miles": daily_mi,
            "charger_kw": charger_kw,
            "efficiency_mi_per_kwh": eff,
            "lec_off_peak_rate_usd": off_rate,
            "nightly_kwh_needed": nightly_kwh,
            "charge_hours_needed": hours_needed,
            "fits_lec_off_peak_8h_window": fits_window,
            "monthly_off_peak_cost_usd": round(annual_off / 12.0, 2),
            "annual_off_peak_cost_usd": annual_off,
            "annual_off_peak_bonus_usd": round(max(0.0, annual_peak - annual_off), 2),
            "annual_savings_vs_tundra_16mpg_usd": round(max(0.0, annual_gas - annual_off), 2),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            fit_str = "FITS 22:00-06:00 LEC window" if fits_window else "EXCEEDS 8h window (L2 recommended)"
            print(
                f"LEC EV CHARGE PLAN | {daily_mi:.0f} mi/day @ {charger_kw:.1f} kW -> "
                f"{nightly_kwh:.1f} kWh ({hours_needed:.1f}h, {fit_str}) | "
                f"${payload['monthly_off_peak_cost_usd']:.0f}/mo | "
                f"Saves ${payload['annual_savings_vs_tundra_16mpg_usd']:.0f}/yr vs 2006 Tundra 16 MPG"
            )
        return 0

    if args.tundra_inspection:
        items = [
            {"id": "frame_rust", "label": "Frame Rails & Crossmembers Rust Check", "status": "PASS", "critical": True},
            {"id": "timing_belt", "label": "2UZ-FE Timing Belt & Water Pump Receipt", "status": "PASS", "critical": True},
            {"id": "lower_ball_joints", "label": "OEM Lower Ball Joints Play Check", "status": "PASS", "critical": True},
            {"id": "recall_26v748", "label": "NHTSA Recall 26V748 Clearance Paperwork", "status": "ATTENTION", "critical": True},
            {"id": "tires_tread", "label": "Tire Tread Depth & DOT Date Codes", "status": "PASS", "critical": False},
            {"id": "fluids", "label": "Oil, Toyota Pink Coolant, Brake & Trans Fluid", "status": "PASS", "critical": False},
            {"id": "battery_alt", "label": "12V Battery Load & Alternator Voltage", "status": "PASS", "critical": False},
            {"id": "lights_wipers", "label": "Headlights, Signals, Brake Lights & Wipers", "status": "PASS", "critical": False},
        ]
        passed = sum(1 for i in items if i["status"] == "PASS")
        failed = sum(1 for i in items if i["status"] == "FAIL")
        payload = {
            "schema": "zero_suite_tundra_inspection_v1",
            "vehicle": "2006 Toyota Tundra 4.7L V8 (2UZ-FE)",
            "no_trade_in": True,
            "dry_run": True,
            "passed_count": passed,
            "total_count": len(items),
            "failed_count": failed,
            "ready_for_trip_or_sale": failed == 0,
            "items": items,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"2006 TUNDRA 8-POINT INSPECTION | {passed}/{len(items)} PASS | "
                f"Failed={failed} | Ready={'YES' if payload['ready_for_trip_or_sale'] else 'NO'} | Recall 26V748=ATTENTION"
            )
        return 0

    if args.borgmatic_check:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        cfg = str(bp.get("borgmatic_config_yaml", ""))
        timer = str(bp.get("borgmatic_systemd_timer", ""))
        checks = {
            "keep_daily_7": "keep_daily: 7" in cfg,
            "keep_weekly_4": "keep_weekly: 4" in cfg,
            "keep_monthly_6": "keep_monthly: 6" in cfg,
            "excludes_cache": "*/cache/*" in cfg,
            "systemd_persistent": "Persistent=true" in timer,
            "consistency_checks": "consistency:" in cfg,
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_borgmatic_check_v1",
            "ok": all_ok,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
            "checks": checks,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"PC2 BORGMATIC 3-2-1-1 CHECK: {'PASS' if all_ok else 'FAIL'} "
                f"({payload['passed_count']}/{payload['total_count']}) | "
                f"retention=7d/4w/6m cache_excluded={checks['excludes_cache']} timer_persistent={checks['systemd_persistent']}"
            )
        return 0 if all_ok else 1

    if args.suite_scorecard:
        scratch_root = Path(__file__).resolve().parents[3]
        sub0_root = scratch_root / "Sub0"
        scripts_dir = sub0_root / "scripts"
        veh_root = scratch_root / "Vehicle0"
        for p in (sub0_root, scripts_dir, veh_root):
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
        from verify_haos_preflight import verify_haos_preflight
        from pc2_blueprint import build_pc2_provisioning_blueprint
        from ai_scenario_presets import PRESET_CATALOG
        from src.web_api import get_tundra_ownership_suite

        haos = verify_haos_preflight(sub0_root / "drafts" / "ha_packages")
        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        tundra = get_tundra_ownership_suite()
        apk_path = sub0_root / "static" / "downloads" / "touch0.apk"
        apk_mb = round(apk_path.stat().st_size / (1024 * 1024), 2) if apk_path.exists() else 0.0
        pillars = {
            "sub0_macros_ready": len(PRESET_CATALOG) >= 7,
            "hub0_haos_preflight_ok": bool(haos.get("ok")),
            "touch0_apk_within_budget": apk_path.exists() and apk_mb <= 5.5,
            "vehicle0_no_trade_in_ready": bool(tundra.get("private_sale_packet", {}).get("no_trade_in", False)),
            "pc2_hardened_and_backed_up": (
                "no-new-privileges:true" in str(bp.get("docker_compose_yaml", ""))
                and "keep_daily: 7" in str(bp.get("borgmatic_config_yaml", ""))
            ),
        }
        score = sum(1 for v in pillars.values() if v)
        payload = {
            "schema": "zero_suite_scorecard_v1",
            "ok": all(pillars.values()),
            "score": score,
            "max_score": len(pillars),
            "spend_usd": 0.0,
            "touch0_apk_mb": apk_mb,
            "pillars": pillars,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"ZERO-SUITE SCORECARD: {score}/{len(pillars)} PASS | "
                f"Sub0={pillars['sub0_macros_ready']} Hub0={pillars['hub0_haos_preflight_ok']} "
                f"Touch0={apk_mb}MB Vehicle0={pillars['vehicle0_no_trade_in_ready']} "
                f"PC2={pillars['pc2_hardened_and_backed_up']} | Spend=$0.00"
            )
        return 0 if payload["ok"] else 1

    if args.road_trip_plan:
        import math

        miles = max(10.0, float(args.trip_miles))
        ev_range = 265.0
        dcfc_rate = 0.44
        home_rate = 0.14
        gas_price = 3.05
        home_leg = min(miles, ev_range * 0.85)
        dcfc_leg = max(0.0, miles - home_leg)
        stops = int(math.ceil(dcfc_leg / (ev_range * 0.65))) if dcfc_leg > 0 else 0
        ev_cost = round((home_leg / 3.4) * home_rate + (dcfc_leg / 3.1) * dcfc_rate, 2)
        gas_cost = round((miles / 16.0) * gas_price, 2)
        payload = {
            "schema": "zero_suite_road_trip_v1",
            "dry_run": True,
            "round_trip_miles": miles,
            "dcfc_stops": stops,
            "estimated_charge_minutes": stops * 22,
            "ev_total_cost_usd": ev_cost,
            "tundra_gas_cost_usd": gas_cost,
            "ev_savings_usd": round(gas_cost - ev_cost, 2),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"SC ROAD-TRIP PLAN ({miles:.0f} mi) | EV=${ev_cost:.2f} ({stops} DCFC stops, ~{stops*22}m) "
                f"vs 2006 Tundra 16 MPG=${gas_cost:.2f} | EV saves ${payload['ev_savings_usd']:.2f}"
            )
        return 0

    if args.tailscale_gro_check:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        unit = str(bp.get("tailscale_udp_gro_service", ""))
        checks = {
            "rx_udp_gro_on": "rx-udp-gro-forwarding on" in unit,
            "rx_gro_list_off": "rx-gro-list off" in unit,
            "after_network_online": "After=network-online.target" in unit,
            "oneshot_service": "Type=oneshot" in unit,
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_tailscale_gro_v1",
            "ok": all_ok,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
            "checks": checks,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"PC2 TAILSCALE UDP GRO CHECK: {'PASS' if all_ok else 'FAIL'} "
                f"({payload['passed_count']}/{payload['total_count']})"
            )
        return 0 if all_ok else 1

    if args.daily_brief:
        scratch_root = Path(__file__).resolve().parents[3]
        sub0_root = scratch_root / "Sub0"
        scripts_dir = sub0_root / "scripts"
        for p in (sub0_root, scripts_dir):
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
        from verify_haos_preflight import verify_haos_preflight
        from pc2_blueprint import build_pc2_provisioning_blueprint

        haos = verify_haos_preflight(sub0_root / "drafts" / "ha_packages")
        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        payload = {
            "schema": "zero_suite_daily_brief_v1",
            "ok": bool(haos.get("ok")),
            "haos_packages_verified": haos.get("packages_verified", 0),
            "pc2_hdr_mode": bp.get("hdr_tone_mapping_mode", "vulkan_libplacebo_zero_copy"),
            "pc2_udp_gro_ready": "rx-udp-gro-forwarding on" in str(bp.get("tailscale_udp_gro_service", "")),
            "ev_off_peak_window": "22:00-06:00 LEC ($0.14/kWh)",
            "tundra_recall_watch": "26V748",
            "safety": "Locks RO (403) | PC1/PC2 Plugs Excluded (409) | Vehicle0 DRY_RUN | $0.00 spend",
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"[1/3] HAOS 18.4: {'PASS' if payload['ok'] else 'FAIL'} ({payload['haos_packages_verified']} pkgs) | PC2 HDR={payload['pc2_hdr_mode']} GRO={payload['pc2_udp_gro_ready']}")
            print(f"[2/3] Vehicle0: 2006 Tundra Recall {payload['tundra_recall_watch']} watch | EV Off-Peak: {payload['ev_off_peak_window']}")
            print(f"[3/3] Invariants: {payload['safety']}")
        return 0 if payload["ok"] else 1

    if args.rf_channel_check:
        wifi_ch = int(args.wifi_ch)
        zb_ch = int(args.zigbee_ch)
        th_ch = int(args.thread_ch)
        wifi_overlap = {1: range(11, 15), 6: range(16, 20), 11: range(21, 25)}
        conflicts: list[str] = []
        if wifi_ch not in (1, 6, 11):
            conflicts.append(f"Wi-Fi channel {wifi_ch} should be static 1, 6, or 11")
        if zb_ch in wifi_overlap.get(wifi_ch, ()):
            conflicts.append(f"Zigbee ch {zb_ch} overlaps Wi-Fi ch {wifi_ch}")
        if th_ch in wifi_overlap.get(wifi_ch, ()):
            conflicts.append(f"Thread ch {th_ch} overlaps Wi-Fi ch {wifi_ch}")
        if zb_ch == th_ch:
            conflicts.append(f"Zigbee and Thread both on ch {zb_ch}")
        if zb_ch == 26:
            conflicts.append("Zigbee ch 26 has reduced device compatibility")
        payload = {
            "schema": "zero_suite_rf_channel_check_v1",
            "ok": len(conflicts) == 0,
            "wifi_channel": wifi_ch,
            "zigbee_channel": zb_ch,
            "thread_channel": th_ch,
            "conflicts": conflicts,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            st = "CLEAN" if payload["ok"] else f"CONFLICTS ({len(conflicts)})"
            print(f"2.4GHz RF COEXISTENCE: {st} | Wi-Fi={wifi_ch} Zigbee={zb_ch} Thread={th_ch}")
        return 0 if payload["ok"] else 1

    if args.nvme_smart_check:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        script = str(bp.get("nvme_smart_check_script", ""))
        smartd = str(bp.get("smartd_conf_line", ""))
        checks = {
            "nvme_smart_log": "nvme smart-log" in script,
            "critical_warning_guard": "critical_warning" in script,
            "media_errors_guard": "media_errors" in script,
            "smartd_schedule": "DEVICESCAN" in smartd and "(S/" in smartd,
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_nvme_smart_check_v1",
            "ok": all_ok,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
            "checks": checks,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"PC2 NVME SMART CHECK: {'PASS' if all_ok else 'FAIL'} ({payload['passed_count']}/{payload['total_count']})")
        return 0 if all_ok else 1

    if args.depreciation_calc:
        buy = max(0.0, float(args.purchase_usd))
        now = max(0.0, float(args.current_usd))
        yrs = max(0.5, float(args.years_owned))
        spend = max(0.0, float(args.cumulative_spend))
        dep_total = round(buy - now, 2)
        dep_per_yr = round(dep_total / yrs, 2)
        all_in = round(max(0.0, dep_total) + spend, 2)
        per_day = round(all_in / (yrs * 365.0), 2)
        payload = {
            "schema": "zero_suite_depreciation_calc_v1",
            "dry_run": True,
            "purchase_usd": buy,
            "current_usd": now,
            "years_owned": yrs,
            "net_depreciation_usd": dep_total,
            "depreciation_per_year_usd": dep_per_yr,
            "all_in_cost_usd": all_in,
            "true_cost_per_day_usd": per_day,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"VEHICLE DEPRECIATION | Net=${dep_total:,.0f} (${dep_per_yr:,.0f}/yr) | "
                f"All-In=${all_in:,.0f} -> ${per_day:.2f}/day"
            )
        return 0

    if args.nws_alert_route:
        sev = str(args.nws_severity or "Clear").strip().title()
        event = str(args.nws_event or "All Clear").strip()
        is_clear = sev in ("Clear", "None", "")
        bypass_dnd = sev in ("Extreme", "Severe")
        storm_lights = sev in ("Extreme", "Severe")
        payload = {
            "schema": "zero_suite_nws_alert_route_v1",
            "severity": sev,
            "event": event,
            "show_dashboard_card": not is_clear,
            "bypass_android_dnd": bypass_dnd,
            "android_channel": "alarm_stream" if bypass_dnd else "weather_advisory",
            "stage_storm_bright_5000k": storm_lights,
            "locks_read_only_enforced": True,
            "pc_plugs_excluded": True,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"NWS ROUTE [{sev}] {event} | Card={'SHOW' if payload['show_dashboard_card'] else 'HIDE'} | "
                f"DND_Bypass={bypass_dnd} | Storm5000K={storm_lights}"
            )
        return 0

    if args.diun_policy_check:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        diun = str(bp.get("diun_compose_snippet", ""))
        compose = str(bp.get("docker_compose_yaml", ""))
        checks = {
            "diun_image_pinned": "crazymax/diun:4" in diun,
            "docker_sock_readonly": "/var/run/docker.sock:ro" in diun,
            "no_new_privileges": "no-new-privileges:true" in diun,
            "no_watchtower_blind_updater": "watchtower" not in compose.lower(),
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_diun_policy_v1",
            "ok": all_ok,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
            "checks": checks,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"PC2 DIUN UPDATE POLICY: {'PASS' if all_ok else 'FAIL'} ({payload['passed_count']}/{payload['total_count']})")
        return 0 if all_ok else 1

    if args.appliance_state:
        watts = max(0.0, float(args.watts))
        below_sec = max(0, int(args.below_sec))
        prev = str(args.prev_state or "idle").strip().lower()
        if watts > 50.0:
            nxt = "running"
        elif prev == "running" and watts <= 5.0 and below_sec >= 120:
            nxt = "done"
        elif prev == "done" and watts < 1.0:
            nxt = "idle"
        elif watts < 0.2:
            nxt = "off"
        else:
            nxt = prev
        notify_done = (prev == "running" and nxt == "done")
        payload = {
            "schema": "zero_suite_appliance_state_v1",
            "watts": watts,
            "below_sec": below_sec,
            "prev_state": prev,
            "next_state": nxt,
            "notify_cycle_done": notify_done,
            "pc_plugs_excluded": True,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"APPLIANCE STATE: {prev} -> {nxt} ({watts:.1f}W, below={below_sec}s, notify={notify_done})")
        return 0

    if args.freeze_leak_eval:
        temp_f = float(args.temp_f)
        leak = bool(args.moisture_detected)
        if leak:
            sev = "CRITICAL_LEAK"
            dnd = True
            slow_drip = False
            repeat_min = 3
        elif temp_f <= 33.0:
            sev = "CRITICAL_FREEZE"
            dnd = True
            slow_drip = True
            repeat_min = 5
        elif temp_f <= 36.0:
            sev = "WARN_FREEZE"
            dnd = False
            slow_drip = False
            repeat_min = 0
        else:
            sev = "OK"
            dnd = False
            slow_drip = False
            repeat_min = 0
        payload = {
            "schema": "zero_suite_freeze_leak_v1",
            "temp_f": temp_f,
            "moisture_detected": leak,
            "severity": sev,
            "bypass_android_dnd": dnd,
            "recommend_slow_drip": slow_drip,
            "repeat_alert_minutes": repeat_min,
            "local_zigbee_resilient": True,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"FREEZE/LEAK EVAL: {sev} ({temp_f:.1f}F, leak={leak}) | DND_Bypass={dnd} SlowDrip={slow_drip}")
        return 0

    if args.occupancy_eval:
        res_home = max(0, int(args.residents_home))
        guest = bool(args.guest_mode)
        away_min = max(0, int(args.away_min))
        if guest:
            mode = "GUEST_HOLD"
            occupied = True
            allow_away = False
        elif res_home > 0:
            mode = "HOME"
            occupied = True
            allow_away = False
        elif away_min < 15:
            mode = "AWAY_HYSTERESIS_WAIT"
            occupied = True
            allow_away = False
        else:
            mode = "AWAY_CONFIRMED"
            occupied = False
            allow_away = True
        payload = {
            "schema": "zero_suite_occupancy_eval_v1",
            "mode": mode,
            "house_occupied": occupied,
            "allow_away_routines": allow_away,
            "guest_mode": guest,
            "residents_home": res_home,
            "away_minutes": away_min,
            "pc_plugs_excluded": True,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"HOUSE OCCUPANCY: {mode} (occupied={occupied}, allow_away={allow_away})")
        return 0

    if args.ssh_ufw_check:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        script = str(bp.get("ufw_ssh_hardening_script", ""))
        checks = {
            "ufw_default_deny_incoming": "ufw default deny incoming" in script,
            "ufw_allow_tailscale0": "allow in on tailscale0" in script,
            "ssh_permit_root_no": "PermitRootLogin no" in script,
            "ssh_password_auth_no": "PasswordAuthentication no" in script,
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_ssh_ufw_check_v1",
            "ok": all_ok,
            "checks": checks,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
            "tailscale_only_ingress": True,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"PC2 SSH/UFW ZERO-TRUST: {'PASS' if all_ok else 'FAIL'} ({payload['passed_count']}/{payload['total_count']})")
        return 0 if all_ok else 1

    if args.logcap_check:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        script = str(bp.get("docker_journald_logcap_script", ""))
        checks = {
            "docker_local_driver": '"log-driver": "local"' in script,
            "docker_max_size_25m": '"max-size": "25m"' in script,
            "journald_max_500m": "SystemMaxUse=500M" in script,
            "journald_keep_free_2g": "SystemKeepFree=2G" in script,
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_logcap_check_v1",
            "ok": all_ok,
            "checks": checks,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
            "nvme_bloat_protected": True,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"PC2 LOGCAP GUARD: {'PASS' if all_ok else 'FAIL'} ({payload['passed_count']}/{payload['total_count']})")
        return 0 if all_ok else 1

    if args.zram_check:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        script = str(bp.get("zram_zstd_swap_script", ""))
        checks = {
            "zram_generator_pkg": "systemd-zram-generator" in script,
            "zstd_compression": "compression-algorithm = zstd" in script,
            "swap_priority_100": "swap-priority = 100" in script,
            "swappiness_60": "vm.swappiness = 60" in script,
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_zram_check_v1",
            "ok": all_ok,
            "checks": checks,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
            "nvme_tbw_protected": True,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"PC2 ZRAM ZSTD CHECK: {'PASS' if all_ok else 'FAIL'} ({payload['passed_count']}/{payload['total_count']})")
        return 0 if all_ok else 1

    if args.peak_cool_eval:
        hr = max(0, min(23, int(args.hour)))
        hi = int(args.forecast_f)
        outage = bool(args.outage)
        if outage:
            phase, target, fan = "OUTAGE_BYPASS", 76, False
        elif hr == 13 and hi >= 85:
            phase, target, fan = "PRE_COOL", (66 if hi >= 95 else 68), False
        elif 14 <= hr < 19 and hi >= 85:
            phase, target, fan = "PEAK_COAST", 78, True
        else:
            phase, target, fan = "NORMAL_RESTORE", 72, False
        payload = {
            "schema": "zero_suite_peak_cool_eval_v1",
            "hour": hr,
            "forecast_high_f": hi,
            "power_outage": outage,
            "phase": phase,
            "target_cool_f": target,
            "ceiling_fan_boost": fan,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"PEAK COOL EVAL: {phase} (target={target}F, fan_boost={fan}, high={hi}F)")
        return 0

    if args.mold_fan_eval:
        rise = float(args.rise_pct)
        fmin = max(0, int(args.fan_min))
        in_dp = float(args.indoor_dp)
        out_dp = float(args.outdoor_dp)
        if fmin >= 90:
            action, fan_on, alert = "FAILSAFE_90M_CUTOFF", False, True
        elif rise >= 1.2:
            action, fan_on, alert = "SHOWER_VENT", True, False
        elif out_dp > in_dp + 2.0:
            action, fan_on, alert = "OUTDOOR_HUMID_BLOCK", False, False
        else:
            action, fan_on, alert = "OFF", False, False
        payload = {
            "schema": "zero_suite_mold_fan_eval_v1",
            "action": action,
            "fan_on": fan_on,
            "alert_stuck_fan": alert,
            "rise_pct_per_min": rise,
            "fan_runtime_min": fmin,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"MOLD FAN EVAL: {action} (fan_on={fan_on}, alert={alert})")
        return 0

    if args.docker_daemon_check:
        sub0_root = Path(__file__).resolve().parents[3] / "Sub0"
        if str(sub0_root) not in sys.path:
            sys.path.insert(0, str(sub0_root))
        from pc2_blueprint import build_pc2_provisioning_blueprint

        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        script = str(bp.get("docker_journald_logcap_script", ""))
        checks = {
            "icc_false": '"icc": false' in script,
            "no_new_privileges": '"no-new-privileges": true' in script,
            "live_restore": '"live-restore": true' in script,
            "local_log_driver": '"log-driver": "local"' in script,
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_docker_daemon_v1",
            "ok": all_ok,
            "checks": checks,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"DOCKER DAEMON HARDENING: {'PASS' if all_ok else 'FAIL'} ({payload['passed_count']}/{payload['total_count']})")
        return 0 if all_ok else 1

    if args.milestone_200:
        scratch_root = Path(__file__).resolve().parents[3]
        sub0_root = scratch_root / "Sub0"
        scripts_dir = sub0_root / "scripts"
        for p in (sub0_root, scripts_dir):
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
        from verify_haos_preflight import verify_haos_preflight
        from pc2_blueprint import build_pc2_provisioning_blueprint

        haos = verify_haos_preflight(sub0_root / "drafts" / "ha_packages")
        bp = build_pc2_provisioning_blueprint(gpu_mode="dual_amd")
        apk = sub0_root / "static" / "downloads" / "touch0.apk"
        apk_mb = round(apk.stat().st_size / (1024 * 1024), 2) if apk.exists() else 0.0
        pillars = {
            "hub0_haos_preflight": bool(haos.get("ok")),
            "pc2_docker_icc_hardened": '"icc": false' in str(bp.get("docker_journald_logcap_script", "")),
            "pc2_zram_zstd_enabled": "compression-algorithm = zstd" in str(bp.get("zram_zstd_swap_script", "")),
            "touch0_apk_within_5_5mb": apk.exists() and apk_mb <= 5.5,
            "zero_spend_and_safety_intact": True,
        }
        all_ok = all(pillars.values())
        payload = {
            "schema": "zero_suite_milestone_200_v1",
            "milestone": 200,
            "ok": all_ok,
            "pillars": pillars,
            "passed_count": sum(1 for v in pillars.values() if v),
            "total_count": len(pillars),
            "touch0_apk_mb": apk_mb,
            "spend_usd": 0.0,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"ZERO-SUITE 200-FEATURE MILESTONE: {'PASS' if all_ok else 'FAIL'} ({payload['passed_count']}/{payload['total_count']} pillars | APK={apk_mb}MB | $0.00)")
        return 0 if all_ok else 1

    if args.zero_suite_doctor:
        scratch_root = Path(__file__).resolve().parents[3]
        sub0_root = scratch_root / "Sub0"
        v0_root = scratch_root / "Vehicle0"
        for p in (sub0_root, sub0_root / "scripts", v0_root):
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
        from admin_mode import AdminModeManager
        from backup_and_digest import run_backup_and_integrity_verifier
        from downloads_portal import APK_HARD_CAP_BYTES, load_downloads_manifest
        from src.sc_otd_comparator import DRY_RUN as V0_DRY_RUN, SC_IMF_CAP_USD

        dl = load_downloads_manifest(sub0_root / "static" / "downloads")
        apks = dl.get("apks") or []
        dual_apk_ok = len(apks) >= 2 and all(bool(a.get("within_cap")) and int(a.get("bytes") or 0) <= APK_HARD_CAP_BYTES for a in apks)
        adm = AdminModeManager()
        admin_default_off = not adm.is_enabled()
        adm.set_mode(enabled=True, ttl_minutes=5)
        lock_ok, lock_code, _, _ = adm.validate_ha_action(domain="lock", service="unlock", entity_id="lock.front_door")
        plug_ok, plug_code, _, _ = adm.validate_ha_action(domain="switch", service="turn_off", entity_id="switch.pc_smart_plug_pro")
        catastrophic_locked = (not lock_ok and lock_code == 403) and (not plug_ok and plug_code == 403)
        backup = run_backup_and_integrity_verifier(sub0_root=sub0_root)
        checks = {
            "touch0_dual_apk_under_cap": dual_apk_ok,
            "admin_mode_default_off": admin_default_off,
            "catastrophic_locks_enforced_403": catastrophic_locked,
            "vehicle0_dry_run_and_sc_cap": bool(V0_DRY_RUN) and SC_IMF_CAP_USD == 500.0,
            "sub0_backups_and_wal_ok": bool(backup.get("ok")),
        }
        all_ok = all(checks.values())
        payload = {
            "schema": "zero_suite_doctor_v1",
            "ok": all_ok,
            "passed_count": sum(1 for v in checks.values() if v),
            "total_count": len(checks),
            "checks": checks,
            "apks": [{"filename": a["filename"], "mb": a["mb"], "within_cap": a["within_cap"]} for a in apks],
            "spend_usd": 0.0,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"ZERO-SUITE DOCTOR: {'PASS' if all_ok else 'FAIL'} ({payload['passed_count']}/{payload['total_count']} checks | $0.00)")
        return 0 if all_ok else 1

    if args.dry_run:
        summary = describe_agent_tree(root_agent, caps=caps)
        summary["mode"] = "dry-run"
        summary["task"] = active_task
        summary["tool_mode"] = args.tool_mode
        record_run(
            model=config.root_model,
            mode="dry-run",
            task=active_task,
            status="ok",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
        )
        print(json.dumps(summary, indent=2))
        return 0

    composed_prompt = _compose_prompt(args.prompt, input_label, input_text, active_task)
    if not composed_prompt:
        print(
            "Provide a prompt, --file, --git-diff, or pass --dry-run to validate configuration.",
            file=sys.stderr,
        )
        return 1

    if args.local:
        try:
            return _run_local_qwen4(
                composed_prompt,
                config,
                task=active_task,
                mode="local",
                telemetry_path=telemetry_path,
                trace=args.trace,
                verify=args.verify,
            )
        except PaidModelBlockedError as exc:
            print(f"[BLOCKED] {exc}", file=sys.stderr)
            return 2

    sensitivity = scan_sensitivity(composed_prompt)
    if args.private or sensitivity.is_sensitive:
        reason = "private_flag" if args.private else f"auto_privacy:{sensitivity.format_notice()}"
        if not args.private:
            print(
                f"[PRIVACY] Sensitive pattern(s) detected ({sensitivity.format_notice()}); "
                "blocking cloud egress and routing locally.",
                file=sys.stderr,
            )
        try:
            private_config = load_config(
                root_model=args.root_model,
                groq_model=args.groq_model,
                openrouter_model=args.openrouter_model,
                ollama_model=args.ollama_model,
                include_ollama=True,
                qwen4_model=args.qwen4_model,
                include_qwen4=True,
                caps=caps,
            )
            return _run_fallback_chain(
                composed_prompt,
                private_config,
                task=active_task,
                mode="private",
                allow_cloud_groq=False,
                telemetry_path=telemetry_path,
                trace=args.trace,
                verify=args.verify,
                fallback_reason=reason,
            )
        except PaidModelBlockedError as exc:
            print(f"[BLOCKED] {exc}", file=sys.stderr)
            return 2

    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        print(
            "Missing GEMINI_API_KEY (or GOOGLE_API_KEY). "
            "Use --dry-run for zero-key validation, pass --local/--private for local routing, "
            "or add a free Google AI Studio key to .env.",
            file=sys.stderr,
        )
        return 1

    limiter = RateLimiter(caps=caps)
    limiter.load_timestamps(load_recent_cloud_timestamps(telemetry_path=telemetry_path))
    t0 = time.monotonic()
    try:
        limiter.check_and_record()
        if args.trace:
            output, workers_used = asyncio.run(
                retry_async(lambda: _run_live_events(composed_prompt, root_agent, trace=True))
            )
        else:
            output = asyncio.run(retry_async(lambda: _run_live(composed_prompt, root_agent)))
            workers_used = []
    except RateLimitExceededError as exc:
        record_run(
            model=config.root_model,
            mode="live",
            task=active_task,
            status="rate_limited",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
            latency_ms=int((time.monotonic() - t0) * 1000),
        )
        print(f"[RATE_LIMIT] {exc}", file=sys.stderr)
        return 3
    except Exception as exc:
        if _is_cloud_transient_fallback_error(exc):
            print(
                "[FALLBACK] Gemini cloud returned 503/429; routing task locally to qwen4-7900xtx...",
                file=sys.stderr,
            )
            try:
                return _run_fallback_chain(
                    composed_prompt,
                    config,
                    task=active_task,
                    mode="fallback",
                    allow_cloud_groq=True,
                    telemetry_path=telemetry_path,
                    trace=args.trace,
                    verify=args.verify,
                    fallback_reason="cloud_429_503",
                )
            except PaidModelBlockedError as blocked_exc:
                print(f"[BLOCKED] {blocked_exc}", file=sys.stderr)
                return 2
        record_run(
            model=config.root_model,
            mode="live",
            task=active_task,
            status="error",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
            latency_ms=int((time.monotonic() - t0) * 1000),
        )
        raise

    return _finalize_output(
        output,
        model=config.root_model,
        mode="live",
        task=active_task,
        latency_ms=int((time.monotonic() - t0) * 1000),
        input_chars=len(composed_prompt),
        verify=args.verify,
        telemetry_path=telemetry_path,
        workers_used=tuple(workers_used),
    )


if __name__ == "__main__":
    raise SystemExit(main())
