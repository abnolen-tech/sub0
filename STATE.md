# Project State

## Objective
- Build and launch **Sub0** (`src/sub0/`), a local, strictly `$0.00` Google ADK multi-model orchestrator on Windows with fail-closed allowlists, `GOOGLE_GENAI_USE_VERTEXAI=FALSE` enforcement, loopback-only Ollama with pre-flight reachability, token/rate caps, transient 429/503 retry logic, local JSONL telemetry, `--stats` reporting, safe read-only `--file` input, `--task` workflow routing, portfolio `README.md`, and cross-platform CI.

## Current State
- **Phase:** Phase 5 (Package Polish, Portfolio `README.md`, Cross-Platform CI, & Pre-Push Security Audit) — **Complete, awaiting user approval at Stop Gate before `git init`/`commit`/`push`**
- **Last Verified:** 2026-12-09
  - `pyproject.toml` aligned to `name = "sub0"`, `packages = ["src/sub0"]`, `sub0 = "sub0.cli:main"` (`sub0==0.2.0` editable install in `.venv`)
  - Root MIT `LICENSE` created
  - `.\.venv\Scripts\python.exe -m pytest -v` — **38 passed in 1.84s** (`14` in `tests/test_io_guard.py`, `24` in `tests/test_smoke.py`)
  - `.\.venv\Scripts\sub0.exe --dry-run` — **exit code 0**, zero network calls, zero API keys
  - Pre-push secret scan across all non-ignored/non-`.env` files — **0 matches** (`AIza`, `gsk_`, `sk-or-`)
  - `.gitignore` excludes `.env`, `.venv/`, `.sub0/`, `__pycache__/`, `.pytest_cache/`, `*.egg-info/`, `dist/` (`git check-ignore` requires `git init` first)

## Settled Decisions (do not relitigate)
- Fail-closed `$0.00` allowlist (`PaidModelBlockedError`), blocking `gemini-4-neon`, `pro`, `ultra`, `argon`, `carbon`, `imagen`, `veo`, `gpt-4`, `claude`, etc.; requiring `:free` on OpenRouter (`openrouter/openrouter/free` and `openrouter/free` permitted); enforcing `GOOGLE_GENAI_USE_VERTEXAI=FALSE`; and restricting Ollama to `localhost` / `127.0.0.1` / `::1`.
- Active `$0.00` default model slugs: `gemini-4-hydrogen` (root), `groq/openai/gpt-oss-20b` (Groq), `openrouter/openrouter/free` (OpenRouter), `ollama_chat/gpt-oss:20b` (local loopback Ollama `AgentTool`).
- Legacy `src/orchestrator/` files and tests removed manually; `src/sub0/` is the sole active package.

## Active Files
- `pyproject.toml` & `.gitignore` — `name = "sub0"`, `sub0 = "sub0.cli:main"`, excludes `.env`, `.venv/`, `.sub0/`, etc.
- `README.md` — Portfolio documentation with Mermaid architecture diagram, guardrails table, and PowerShell quickstart
- `.github/workflows/ci.yml` — Cross-platform CI (`windows-latest`, `ubuntu-latest`) running `pytest -v` and `sub0 --dry-run` offline
- `src/sub0/` — `config.py`, `retry.py`, `telemetry.py`, `io_guard.py`, `agent.py`, `cli.py`
- `examples/` — `sample_buggy.py`, `sample_comparison.csv`, `README.md`
- `tests/` — `test_smoke.py` (24), `test_io_guard.py` (14)

## Open Blockers
- None (awaiting `git init` and user approval before committing/pushing)

## Exact Next Step
- Review Phase 5 Stop Gate outputs, optionally remove legacy `src/orchestrator/` files, initialize git (`git init`), and approve commit/push.
