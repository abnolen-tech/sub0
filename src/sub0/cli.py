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
from google.genai import types

from sub0.agent import VALID_TASKS, build_agent_tree, describe_agent_tree
from sub0.config import (
    PaidModelBlockedError,
    RateLimiter,
    RateLimitExceededError,
    TokenAndRateCaps,
    load_config,
)
from sub0.io_guard import UnsafeFileAccessError, load_safe_text_file
from sub0.retry import retry_async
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
    parser.add_argument("--root-model", default=None, help="Override root Gemini model.")
    parser.add_argument("--groq-model", default=None, help="Override Groq LiteLlm model.")
    parser.add_argument(
        "--openrouter-model",
        default=None,
        help="Override OpenRouter ':free' model.",
    )
    parser.add_argument("--ollama-model", default=None, help="Override local Ollama model.")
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
            caps=caps,
        )
        root_agent = build_agent_tree(
            config,
            task=args.task,
            check_ollama=not args.dry_run,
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

    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        print(
            "Missing GEMINI_API_KEY (or GOOGLE_API_KEY). "
            "Use --dry-run for zero-key validation or add a free Google AI Studio key to .env.",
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
    except Exception:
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
