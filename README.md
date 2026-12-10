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
| **Fail-Closed `$0.00` Allowlist** | Only verified free-tier models (`gemini-4-hydrogen`, `groq/openai/gpt-oss-20b`, `openrouter/openrouter/free` / `:free`, `ollama_chat/gpt-oss:20b`); paid slugs raise `PaidModelBlockedError` | `src/sub0/config.py` |
| **No Vertex AI Billing** | Enforces `GOOGLE_GENAI_USE_VERTEXAI=FALSE` before any agent or model is constructed | `src/sub0/config.py` |
| **Loopback-Only Local LLM** | Restricts Ollama base URL to `localhost`, `127.0.0.1`, or `::1` and auto-bypasses `NO_PROXY` | `src/sub0/config.py`, `src/sub0/agent.py` |
| **Token & Rate Caps** | Hard caps of `8,192` input / `4,096` output tokens and `15 RPM` / `250 RPD` via sliding-window `RateLimiter` | `src/sub0/config.py` |
| **Transient Retry & Fail-Fast** | Bounded exponential backoff with jitter on HTTP `429` and `503`/`UNAVAILABLE`; fails fast on `400`/`401`/`403`/`404`, `PaidModelBlockedError`, and `RateLimitExceededError` | `src/sub0/retry.py` |
| **Safe Read-Only I/O Guard** | `16,000`-character cap; blocks `.env`, `.env.*`, `*.key`, `*.pem`, secret/credential filenames, and path traversal | `src/sub0/io_guard.py` |
| **Secret-Free Telemetry** | Logs `timestamp`, `provider`, `model`, `mode`, `task`, `status`, and `zero_cost_verified` to git-ignored `.sub0/runs.jsonl` | `src/sub0/telemetry.py` |

## Windows PowerShell Quickstart

```powershell
# 1. Validate config and print ADK agent tree (zero network calls, zero API keys)
.\.venv\Scripts\sub0.exe --dry-run

# 2. Run a code review on the sample buggy script
.\.venv\Scripts\sub0.exe --file examples/sample_buggy.py --task code-review

# 3. Compare providers/models in the sample CSV
.\.venv\Scripts\sub0.exe --file examples/sample_comparison.csv --task csv-compare

# 4. View local run telemetry summary
.\.venv\Scripts\sub0.exe --stats
```

## Verified Test Output

```text
.\.venv\Scripts\python.exe -m pytest -v
============================= 38 passed in 1.84s ==============================
```
