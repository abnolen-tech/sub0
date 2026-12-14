"""CLI entry point for Sub0 ($0.00 Google ADK multi-model orchestrator)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from google.adk.runners import InMemoryRunner
from google.genai import errors as genai_errors
from google.genai import types

from sub0.agent import (
    VALID_TASKS,
    build_agent_tree,
    build_local_qwen4_agent,
    describe_agent_tree,
    is_qwen4_reachable,
    qwen4_health_url,
)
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
from sub0.io_guard import UnsafeFileAccessError, load_safe_text_file
from sub0.retry import _iter_exception_chain, retry_async
from sub0.telemetry import format_stats_table, record_run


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


async def _run_live(prompt: str, root_agent: object) -> str:
    runner = InMemoryRunner(agent=root_agent, app_name="sub0")  # type: ignore[arg-type]
    session = await runner.session_service.create_session(
        app_name="sub0",
        user_id="local-user",
    )
    content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    chunks: list[str] = []
    async for event in runner.run_async(
        user_id="local-user",
        session_id=session.id,
        new_message=content,
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if getattr(part, "text", None):
                    chunks.append(part.text)
    return "".join(chunks)


def _compose_prompt(prompt: str | None, file_path: str | None, file_text: str | None, task: str) -> str:
    if file_text is None:
        return prompt or ""
    header = f"Task: {task}\nFile: {file_path}\n\n```\n{file_text}\n```"
    if prompt:
        return f"{prompt}\n\n{header}"
    if task == "code-review":
        return f"Perform a thorough code review of this file, listing each bug and how to fix it.\n\n{header}"
    if task == "csv-compare":
        return f"Compare and summarize the rows, trade-offs, and key takeaways in this CSV.\n\n{header}"
    return f"Analyze the following file:\n\n{header}"


def _is_cloud_transient_fallback_error(exc: BaseException) -> bool:
    """Return True if exc chain contains a Gemini API/ServerError with code 503 or 429."""
    for current in _iter_exception_chain(exc):
        if isinstance(current, (genai_errors.ServerError, genai_errors.APIError)):
            code = getattr(current, "code", None)
            if code in {429, 503}:
                return True
    return False


def _run_local_qwen4(
    composed_prompt: str,
    config: Sub0Config,
    *,
    task: str,
    mode: str,
    telemetry_path: Path | None,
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
        )
        print(
            f"[LOCAL_UNAVAILABLE] Local Qwen4 server is unreachable at {health_url}. "
            "Start the Qwen4-HomeServer-7900XTX scheduled task "
            "(or run scripts/start-qwen4-server.ps1) and retry.",
            file=sys.stderr,
        )
        return 1

    local_agent = build_local_qwen4_agent(config)
    try:
        output = asyncio.run(_run_live(composed_prompt, local_agent))
    except Exception:
        record_run(
            model=local_model,
            mode=mode,
            task=task,
            status="error",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
        )
        raise

    record_run(
        model=local_model,
        mode=mode,
        task=task,
        status="ok",
        zero_cost_verified=True,
        telemetry_path=telemetry_path,
    )
    print(output)
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    telemetry_path: Path | None = None,
) -> int:
    """Run the Sub0 CLI."""
    args = parse_args(argv)
    if args.stats:
        print(format_stats_table(telemetry_path=telemetry_path))
        return 0

    file_text: str | None = None
    if args.file is not None:
        try:
            file_text = load_safe_text_file(args.file)
        except UnsafeFileAccessError as exc:
            print(f"[IO_BLOCKED] {exc}", file=sys.stderr)
            return 2

    caps = TokenAndRateCaps()

    try:
        config = load_config(
            root_model=args.root_model,
            groq_model=args.groq_model,
            openrouter_model=args.openrouter_model,
            ollama_model=args.ollama_model,
            include_ollama=True if args.include_ollama else None,
            qwen4_model=args.qwen4_model,
            include_qwen4=True if (args.include_qwen4 or args.local) else None,
            caps=caps,
        )
        root_agent = build_agent_tree(
            config,
            task=args.task,
            check_ollama=not (args.dry_run or args.local),
        )
    except PaidModelBlockedError as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        summary = describe_agent_tree(root_agent, caps=caps)
        summary["mode"] = "dry-run"
        summary["task"] = args.task
        record_run(
            model=config.root_model,
            mode="dry-run",
            task=args.task,
            status="ok",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
        )
        print(json.dumps(summary, indent=2))
        return 0

    composed_prompt = _compose_prompt(args.prompt, args.file, file_text, args.task)
    if not composed_prompt:
        print(
            "Provide a prompt, --file, or pass --dry-run to validate configuration.",
            file=sys.stderr,
        )
        return 1

    if args.local:
        try:
            return _run_local_qwen4(
                composed_prompt,
                config,
                task=args.task,
                mode="local",
                telemetry_path=telemetry_path,
            )
        except PaidModelBlockedError as exc:
            print(f"[BLOCKED] {exc}", file=sys.stderr)
            return 2

    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        print(
            "Missing GEMINI_API_KEY (or GOOGLE_API_KEY). "
            "Use --dry-run for zero-key validation, pass --local for local Qwen4, "
            "or add a free Google AI Studio key to .env.",
            file=sys.stderr,
        )
        return 1

    limiter = RateLimiter(caps=caps)
    try:
        limiter.check_and_record()
        output = asyncio.run(retry_async(lambda: _run_live(composed_prompt, root_agent)))
    except RateLimitExceededError as exc:
        record_run(
            model=config.root_model,
            mode="live",
            task=args.task,
            status="rate_limited",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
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
                return _run_local_qwen4(
                    composed_prompt,
                    config,
                    task=args.task,
                    mode="fallback",
                    telemetry_path=telemetry_path,
                )
            except PaidModelBlockedError as blocked_exc:
                print(f"[BLOCKED] {blocked_exc}", file=sys.stderr)
                return 2
        record_run(
            model=config.root_model,
            mode="live",
            task=args.task,
            status="error",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
        )
        raise

    record_run(
        model=config.root_model,
        mode="live",
        task=args.task,
        status="ok",
        zero_cost_verified=True,
        telemetry_path=telemetry_path,
    )
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
