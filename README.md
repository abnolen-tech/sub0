# Sub0

**Local, strictly `$0.00` Google ADK multi-model AI orchestrator with fail-closed cost guardrails.**

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![Cost $0.00 Strict](https://img.shields.io/badge/cost-%240.00%20strict-brightgreen.svg)
![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey.svg)
[![Sub0 CI](https://github.com/abnolen-tech/sub0/actions/workflows/ci.yml/badge.svg)](https://github.com/abnolen-tech/sub0/actions/workflows/ci.yml)

---

## Problem Statement

Multi-model agent workflows often risk accidental cloud billing through misconfigured model slugs, Vertex AI fallback, unbounded retries, or unguarded file inputs. **Sub0** solves this with code-level, fail-closed `$0.00` guardrails: every model, endpoint, token/rate budget, retry policy, and file read is verified before a request can be constructed.

## Architecture

```mermaid
flowchart TD
    CLI["sub0 CLI (--task / --file / --dry-run / --stats)"] --> Guard["config.py ($0.00 Allowlist & Caps)"]
    CLI --> IOGuard["io_guard.py (Read-Only, 16k Char Cap, Secret Block)"]
    Guard --> Root["Root ADK Agent (gemini-4-hydrogen)"]
    Root --> Groq["groq_fast_worker (groq/openai/gpt-oss-20b)"]
    Root --> OR["openrouter_free_worker (openrouter/openrouter/free)"]
    Root --> PreFlight{"Ollama Pre-Flight (localhost:11434)"}
    PreFlight -- "Reachable" --> Ollama["ollama_local_worker (AgentTool: ollama_chat/gpt-oss:20b)"]
    PreFlight -- "Unreachable: Fallback" --> Cloud["Free Cloud Workers Only"]
    CLI --> Telemetry[".sub0/runs.jsonl (Secret-Free Telemetry)"]
```

## Engineering Guardrails

| Guardrail | Enforcement | Module |
| :--- | :--- | :--- |
| **Fail-Closed `$0.00` Allowlist** | Only verified free-tier and local models (`gemini-4-hydrogen`, `openai/qwen4-7900xtx`, `groq/openai/gpt-oss-20b`, `openrouter/openrouter/free` / `:free`, `ollama_chat/gpt-oss:20b`); paid slugs raise `PaidModelBlockedError` | `src/sub0/config.py` |
| **No Vertex AI Billing** | Enforces `GOOGLE_GENAI_USE_VERTEXAI=FALSE` before any agent or model is constructed | `src/sub0/config.py` |
| **Loopback / RFC1918 Local LLMs** | Restricts Ollama to loopback (`localhost`, `127.0.0.1`, `::1`) and `qwen4-7900xtx` to loopback/RFC1918 with `trust_env=False` health probes and `NO_PROXY` auto-bypass | `src/sub0/config.py`, `src/sub0/agent.py` |
| **Persistent Token & Rate Caps** | Hard caps of `8,192` input / `4,096` output tokens and `15 RPM` / `250 RPD` hydrated from live cloud entries in `.sub0/runs.jsonl` | `src/sub0/config.py`, `src/sub0/telemetry.py` |
| **Transient Retry & Multi-Tier Fallback** | Bounded exponential backoff on `429`/`503` + `num_retries=1` on cloud workers; falls back `Gemini -> qwen4-7900xtx -> ollama -> groq` (strict local-only when `--private` or auto-privacy triggers) | `src/sub0/retry.py`, `src/sub0/cli.py` |
| **Safe Read-Only I/O & Git Diff Guard** | `16,000`-character cap; blocks `.env`, `*.key`, `*.pem`, secret filenames, and path traversal on both `--file` and `--git-diff` (`git diff --staged`) | `src/sub0/io_guard.py` |
| **Privacy Scanner & Injection Fence** | Auto-detects API keys, private keys, emails, and RFC1918 IPs (zero-egress local routing, secret-free notices) and wraps untrusted file/diff text in `<untrusted_data>` tags | `src/sub0/privacy.py` |
| **Deterministic Output Verification** | Checks fenced Python (`ast.parse`), JSON (`json.loads`), and PowerShell (destructive-cmdlet blocklist) blocks via `--verify` | `src/sub0/verify.py` |
| **Secret-Free Telemetry & Benchmarking** | Logs `timestamp`, `provider` (including `local-qwen4`), `model`, `mode`, `task`, `status`, `latency_ms`, `workers_used`, `fallback_reason`, and `zero_cost_verified` to `.sub0/runs.jsonl`; tournament results saved to `.sub0/bench_latest.json` | `src/sub0/telemetry.py`, `src/sub0/bench.py` |

## Windows PowerShell Quickstart

```powershell
# 1. Validate config and print ADK agent tree (zero network calls, zero API keys)
.\.venv\Scripts\sub0.exe --dry-run
.\.venv\Scripts\sub0.exe --dry-run --tool-mode

# 2. Direct local Qwen4 or strict zero-egress private review (with injection fence + --verify)
.\.venv\Scripts\sub0.exe --local "Write a fast binary search in Python"
.\.venv\Scripts\sub0.exe --file examples/sample_buggy.py --task code-review --private --verify

# 3. Pre-commit staged diff review (read-only, secret files blocked)
.\.venv\Scripts\sub0.exe --git-diff --private --trace

# 4. Compare providers/models in the sample CSV
.\.venv\Scripts\sub0.exe --file examples/sample_comparison.csv --task csv-compare

# 5. Benchmark tournament & telemetry stats
.\.venv\Scripts\sub0.exe --bench --dry-run
.\.venv\Scripts\sub0.exe --stats

# 6. Start the zero-dependency stdio MCP server (sub0_status, sub0_verify_output, sub0_local_review, sub0_run)
.\.venv\Scripts\python.exe -m sub0.mcp_server
# (or: .\.venv\Scripts\sub0.exe --mcp)
```

## Antigravity Quota Offload (`Qwen4 + Sub0`)

Offload boilerplate generation, file reviews, CSV comparisons, and staged-diff checks to local RX 7900 XTX Qwen4 (`127.0.0.1:8080/v1`) before spending Antigravity cloud turns:

- `.\.venv\Scripts\sub0.exe --local "<prompt>"` — routes directly to `qwen4_local_worker` (`openai/qwen4-7900xtx`) with zero `google.genai` calls.
- `.\.venv\Scripts\sub0.exe --file <path> --task code-review --private --verify` — enforces `io_guard.py` (16k cap, blocks `.env`/keys), `<untrusted_data>` fence, zero cloud egress, and `--verify` syntax/AST checks.
- `.\.venv\Scripts\sub0.exe --git-diff --private --trace` — reviews `git diff --staged` locally without secret leakage.
- `.\.venv\Scripts\python.exe -m sub0.mcp_server` — exposes `sub0_local_review`, `sub0_verify_output`, `sub0_status`, and `sub0_run` over stdio MCP.

## OpenRouter `$0/mo` Free-Tier Quota Math

OpenRouter's free tier (`:free` / `openrouter/openrouter/free`) is strictly capped at **20 RPM / 50 RPD**, and **failed requests (HTTP 429 / 500 / 502 / 503 / 504) count against the 50 RPD budget**. Warn at `45/50` and fail closed at `50/50` — never add aggressive retry loops around OpenRouter fallback calls.

## Verified Test Output

```text
.\.venv\Scripts\python.exe -m pytest -q
111 passed
```
