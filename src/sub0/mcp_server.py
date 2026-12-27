"""Zero-dependency stdio JSON-RPC 2.0 MCP server for Sub0 ($0.00 local/free workers)."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sub0.agent import (
    VALID_TASKS,
    build_agent_tree,
    build_local_ollama_agent,
    build_local_qwen4_agent,
    describe_agent_tree,
    is_ollama_reachable,
    is_qwen4_reachable,
)
from sub0.compress import redact_sensitive_text
from sub0.config import (
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_QWEN4_MODEL,
    PaidModelBlockedError,
    RateLimiter,
    RateLimitExceededError,
    TokenAndRateCaps,
    estimate_tokens,
    load_config,
)
from sub0.io_guard import UnsafeFileAccessError, load_safe_text_file
from sub0.privacy import scan_sensitivity, wrap_untrusted_data
from sub0.telemetry import (
    format_stats_table,
    load_recent_cloud_timestamps,
    record_run,
)
from sub0.verify import verify_output_text

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "sub0"
SERVER_VERSION = "0.2.0"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "sub0_status",
        "description": "Return Sub0 $0.00 config, ADK agent tree, local health, and telemetry summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_ollama": {"type": "boolean", "default": False},
                "include_qwen4": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "sub0_verify_output",
        "description": "Run deterministic syntax (Python/JSON) and destructive-command (PowerShell) checks on text.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Markdown or fenced code text to validate."},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "sub0_local_review",
        "description": "Review a workspace file or text snippet strictly locally (zero cloud egress).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "Relative workspace file path (guarded by io_guard)."},
                "text": {"type": "string", "description": "Inline text snippet to review locally."},
                "prompt": {"type": "string", "description": "Optional review instructions."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "sub0_run",
        "description": "Run a task through Sub0 ($0.00 fail-closed guardrails; auto-forces local on sensitive data).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "task": {"type": "string", "enum": list(VALID_TASKS), "default": "general"},
                "private": {"type": "boolean", "default": False},
                "include_ollama": {"type": "boolean", "default": False},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
]


_TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    str(tool["name"]): dict(tool["inputSchema"]) for tool in MCP_TOOLS
}


def _validate_tool_arguments(name: str, arguments: dict[str, Any]) -> str | None:
    schema = _TOOL_SCHEMAS.get(name)
    if schema is None:
        return f"Unknown tool: '{name}'"
    if schema.get("additionalProperties") is False:
        allowed = set((schema.get("properties") or {}).keys())
        extra = sorted(str(k) for k in arguments if k not in allowed)
        if extra:
            return f"Unexpected argument(s) for '{name}': {', '.join(extra)}"
    return None


def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _default_run_agent(agent: object, prompt: str) -> str:
    from sub0.cli import _run_live

    return asyncio.run(_run_live(prompt, agent))


def _execute_tool(
    name: str,
    arguments: dict[str, Any],
    *,
    run_agent_fn: Callable[[object, str], str] | None = None,
    telemetry_path: Path | None = None,
    caps: TokenAndRateCaps | None = None,
) -> dict[str, Any]:
    schema_err = _validate_tool_arguments(name, arguments)
    if schema_err is not None:
        return _text_result(schema_err, is_error=True)

    runner = run_agent_fn or _default_run_agent

    if name == "sub0_status":
        cfg = load_config(
            include_ollama=True if arguments.get("include_ollama") else None,
            include_qwen4=True if arguments.get("include_qwen4") else None,
            caps=caps,
        )
        tree = build_agent_tree(cfg, check_ollama=False)
        status_payload = {
            "tree": describe_agent_tree(tree, caps=cfg.caps),
            "local_health": {
                "qwen4_reachable": is_qwen4_reachable(cfg.qwen4_api_base)
                if cfg.include_qwen4
                else False,
                "ollama_reachable": is_ollama_reachable(cfg.ollama_base_url)
                if cfg.include_ollama
                else False,
            },
            "stats": format_stats_table(telemetry_path=telemetry_path),
        }
        return _text_result(json.dumps(status_payload, indent=2))

    if name == "sub0_verify_output":
        raw_text = arguments.get("text")
        if not isinstance(raw_text, str):
            return _text_result("Argument 'text' must be a string.", is_error=True)
        report = verify_output_text(raw_text)
        payload = {
            "passed": report.passed,
            "blocks_checked": report.blocks_checked,
            "issues": [
                {
                    "language": i.language,
                    "block_index": i.block_index,
                    "severity": i.severity,
                    "message": i.message,
                }
                for i in report.issues
            ],
            "summary": report.format_summary(),
        }
        return _text_result(json.dumps(payload, indent=2), is_error=not report.passed)

    if name == "sub0_local_review":
        file_arg = arguments.get("file")
        text_arg = arguments.get("text")
        prompt_arg = str(arguments.get("prompt") or "Review for bugs, safety, and concise fixes.")
        if file_arg is not None:
            file_text = load_safe_text_file(str(file_arg))
            fenced = wrap_untrusted_data(str(file_arg), file_text)
            full_prompt = f"{prompt_arg}\n\n{fenced}"
        elif isinstance(text_arg, str) and text_arg.strip():
            fenced = wrap_untrusted_data("inline", text_arg)
            full_prompt = f"{prompt_arg}\n\n{fenced}"
        else:
            return _text_result("Provide either 'file' or non-empty 'text'.", is_error=True)

        cfg = load_config(include_qwen4=True, include_ollama=True, caps=caps)
        if cfg.include_qwen4 and is_qwen4_reachable(cfg.qwen4_api_base):
            agent = build_local_qwen4_agent(cfg)
        elif cfg.include_ollama and is_ollama_reachable(cfg.ollama_base_url):
            agent = build_local_ollama_agent(cfg)
        else:
            return _text_result(
                "No local worker reachable (qwen4-7900xtx and Ollama are offline). Cloud egress blocked.",
                is_error=True,
            )
        return _text_result(runner(agent, full_prompt))

    if name == "sub0_run":
        prompt = arguments.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return _text_result("Argument 'prompt' must be a non-empty string.", is_error=True)
        task = str(arguments.get("task") or "general")
        if task not in VALID_TASKS:
            return _text_result(f"Unsupported task '{task}'.", is_error=True)
        force_private = bool(arguments.get("private", False))
        sensitivity = scan_sensitivity(prompt)
        use_local_only = force_private or sensitivity.is_sensitive

        cfg = load_config(
            include_ollama=True if (arguments.get("include_ollama") or use_local_only) else None,
            include_qwen4=True if use_local_only else None,
            caps=caps,
        )
        cfg.caps.check_token_caps(input_tokens=estimate_tokens(prompt))

        if use_local_only:
            if cfg.include_qwen4 and is_qwen4_reachable(cfg.qwen4_api_base):
                agent = build_local_qwen4_agent(cfg)
                local_model = cfg.qwen4_model or DEFAULT_QWEN4_MODEL
            elif cfg.include_ollama and is_ollama_reachable(cfg.ollama_base_url):
                agent = build_local_ollama_agent(cfg)
                local_model = cfg.ollama_model or DEFAULT_OLLAMA_MODEL
            else:
                reason = "private=true" if force_private else sensitivity.format_notice()
                return _text_result(
                    f"Cloud egress blocked ({reason}), and no local worker is reachable.",
                    is_error=True,
                )
            fallback_reason = (
                "private_flag" if force_private else f"auto_privacy:{sensitivity.format_notice()}"
            )
            t0 = time.monotonic()
            try:
                output = runner(agent, prompt)
            except Exception:
                record_run(
                    model=local_model,
                    mode="private",
                    task=task,
                    status="error",
                    zero_cost_verified=True,
                    telemetry_path=telemetry_path,
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    fallback_reason=fallback_reason,
                    estimated_input_chars=len(prompt),
                )
                raise
            record_run(
                model=local_model,
                mode="private",
                task=task,
                status="ok",
                zero_cost_verified=True,
                telemetry_path=telemetry_path,
                latency_ms=int((time.monotonic() - t0) * 1000),
                fallback_reason=fallback_reason,
                estimated_input_chars=len(prompt),
                estimated_output_chars=len(output),
            )
            return _text_result(output)

        limiter = RateLimiter(caps=cfg.caps)
        limiter.load_timestamps(load_recent_cloud_timestamps(telemetry_path=telemetry_path))
        t0 = time.monotonic()
        try:
            limiter.check_and_record()
        except RateLimitExceededError as exc:
            record_run(
                model=cfg.root_model,
                mode="live",
                task=task,
                status="rate_limited",
                zero_cost_verified=True,
                telemetry_path=telemetry_path,
                latency_ms=int((time.monotonic() - t0) * 1000),
                estimated_input_chars=len(prompt),
            )
            return _text_result(f"[RATE_LIMIT] {exc}", is_error=True)

        tree = build_agent_tree(cfg, task=task)
        try:
            output = runner(tree, prompt)
        except Exception:
            record_run(
                model=cfg.root_model,
                mode="live",
                task=task,
                status="error",
                zero_cost_verified=True,
                telemetry_path=telemetry_path,
                latency_ms=int((time.monotonic() - t0) * 1000),
                estimated_input_chars=len(prompt),
            )
            raise
        record_run(
            model=cfg.root_model,
            mode="live",
            task=task,
            status="ok",
            zero_cost_verified=True,
            telemetry_path=telemetry_path,
            latency_ms=int((time.monotonic() - t0) * 1000),
            estimated_input_chars=len(prompt),
            estimated_output_chars=len(output),
        )
        return _text_result(output)

    return _text_result(f"Unknown tool: '{name}'", is_error=True)


def handle_request(
    message: dict[str, Any],
    *,
    run_agent_fn: Callable[[object, str], str] | None = None,
    telemetry_path: Path | None = None,
    caps: TokenAndRateCaps | None = None,
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
    msg_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}

    if not isinstance(method, str):
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32600, "message": "Invalid Request: missing method"},
        }

    # Notifications (no id) require no response.
    if method.startswith("notifications/") or msg_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"tools": MCP_TOOLS},
        }

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(tool_name, str) or not isinstance(arguments, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "Invalid params for tools/call"},
            }
        try:
            result = _execute_tool(
                tool_name,
                arguments,
                run_agent_fn=run_agent_fn,
                telemetry_path=telemetry_path,
                caps=caps,
            )
        except (PaidModelBlockedError, UnsafeFileAccessError, ValueError) as exc:
            safe_msg, _ = redact_sensitive_text(str(exc))
            result = _text_result(f"[BLOCKED] {safe_msg}", is_error=True)
        except Exception as exc:
            safe_msg, _ = redact_sensitive_text(f"{type(exc).__name__}: {exc}")
            result = _text_result(f"[ERROR] {safe_msg}", is_error=True)
        else:
            if result.get("isError") and isinstance(result.get("content"), list):
                for item in result["content"]:
                    if isinstance(item, dict) and isinstance(item.get("text"), str):
                        item["text"], _ = redact_sensitive_text(item["text"])
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    safe_method, _ = redact_sensitive_text(method)
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {safe_method}"},
    }


def main() -> int:
    """Run the Sub0 stdio MCP server loop."""
    for raw_line in sys.stdin:
        line = raw_line.lstrip("\ufeff").strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response: dict[str, Any] | None = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        else:
            if not isinstance(message, dict):
                response = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                }
            else:
                response = handle_request(message)

        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    return 0


def build_mcp_capability_manifest() -> dict[str, Any]:
    """Return typed Sub0 MCP capability manifest with $0.00 cost & token budgets (IDEA-028)."""
    return {
        "schema_version": "1.0",
        "cost_usd": 0.0,
        "provider": "sub0-local-qwen4-7900xtx",
        "capabilities": [
            {"name": "run_sub0", "max_tokens": 8192, "requires_confirmation": False, "cost_usd": 0.0},
            {"name": "local_qwen4_draft", "max_tokens": 16384, "requires_confirmation": False, "cost_usd": 0.0},
            {"name": "apply_patch", "max_tokens": 4096, "requires_confirmation": True, "cost_usd": 0.0},
        ],
    }


def validate_mcp_mutation_gate(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    mutating_tools: frozenset[str] = frozenset({"apply_patch", "send_email", "set_thermostat"}),
) -> dict[str, Any]:
    """Reject unconfirmed mutating tool requests at the MCP boundary (IDEA-028)."""
    if str(tool_name or "").strip().lower() in mutating_tools:
        if arguments.get("confirm") is not True:
            return {"allowed": False, "reason": "confirmation_required", "tool": tool_name}
    return {"allowed": True, "reason": "ok", "tool": tool_name}


def run_zero_cost_dealer_research_pipeline(
    query: str,
    *,
    research_fn,
    audit_fn,
) -> dict[str, Any]:
    """Chain research lookup + SC tax/OTD audit locally at $0.00 (no outbound email) (IDEA-044)."""
    quotes = research_fn(query) or []
    verified_updates = [audit_fn(q) for q in quotes]
    return {
        "query": query,
        "verified_updates": verified_updates,
        "count": len(verified_updates),
        "outbound_email_sent": False,
        "cost_usd": 0.0,
    }


class PersonalStackKnowledgeGraph:
    """Local SQLite entity graph linking home, EV, dealer threads, and repos (IDEA-086)."""

    def __init__(self, db_path: str = ":memory:") -> None:
        import sqlite3

        self._conn = sqlite3.connect(str(db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS entities ("
            "entity_id TEXT PRIMARY KEY, kind TEXT, name TEXT, metadata_json TEXT)"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS edges ("
            "src_id TEXT, relation TEXT, dst_id TEXT, PRIMARY KEY (src_id, relation, dst_id))"
        )
        self._conn.commit()

    def upsert_entity(self, entity_id: str, kind: str, name: str, metadata: dict | None = None) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO entities VALUES (?, ?, ?, ?)",
            (str(entity_id), str(kind), str(name), json.dumps(metadata or {})),
        )
        self._conn.commit()

    def link_entities(self, src_id: str, relation: str, dst_id: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO edges VALUES (?, ?, ?)",
            (str(src_id), str(relation), str(dst_id)),
        )
        self._conn.commit()

    def query_neighbors(self, entity_id: str) -> list[dict[str, Any]]:
        cur = self._conn.execute(
            "SELECT e.relation, n.entity_id, n.kind, n.name, n.metadata_json "
            "FROM edges e JOIN entities n ON n.entity_id = e.dst_id WHERE e.src_id = ?",
            (str(entity_id),),
        )
        return [
            {
                "relation": r["relation"],
                "entity_id": r["entity_id"],
                "kind": r["kind"],
                "name": r["name"],
                "metadata": json.loads(r["metadata_json"] or "{}"),
            }
            for r in cur.fetchall()
        ]

    def search(self, query: str) -> list[dict[str, Any]]:
        like = f"%{query}%"
        cur = self._conn.execute(
            "SELECT entity_id, kind, name, metadata_json FROM entities WHERE name LIKE ? OR kind LIKE ?",
            (like, like),
        )
        return [dict(r) for r in cur.fetchall()]

    def close(self) -> None:
        self._conn.close()


class MCPToolLatencyTracker:
    """Tracks in-memory call counts, median latency, and error tallies per MCP tool (IDEA-068)."""

    def __init__(self) -> None:
        self._durations: dict[str, list[float]] = {}
        self._errors: dict[str, int] = {}

    def record(self, tool_name: str, duration_ms: float, *, ok: bool = True) -> None:
        key = str(tool_name)
        self._durations.setdefault(key, []).append(max(0.0, float(duration_ms)))
        if not ok:
            self._errors[key] = self._errors.get(key, 0) + 1

    def summary(self) -> dict[str, dict[str, Any]]:
        import statistics

        out: dict[str, dict[str, Any]] = {}
        for name, durs in self._durations.items():
            out[name] = {
                "calls": len(durs),
                "median_ms": round(float(statistics.median(durs)), 2),
                "errors": self._errors.get(name, 0),
            }
        return out


if __name__ == "__main__":
    raise SystemExit(main())
