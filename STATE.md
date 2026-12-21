# Project State

## Objective
- Build and launch **Sub0** (`src/sub0/`), a local, strictly `$0.00` Google ADK multi-model orchestrator on Windows with fail-closed allowlists, `GOOGLE_GENAI_USE_VERTEXAI=FALSE` enforcement, loopback-only local providers (`qwen4-7900xtx` / Ollama), token/rate caps, transient `429`/`503` retry + fallback logic, local JSONL telemetry, `--stats` reporting, safe read-only `--file` input, and `--task` workflow routing.

## Current State
- **Phase:** Buckets A/B/C implemented on `main` (uncommitted) — hardening, deterministic verification, privacy routing, `--git-diff`, `--bench`, and stdio `sub0-mcp`
- **Last Checked:** 2026-12-20
  - Sub0 pytest: `84 passed` (with `test_sub0_upgrades.py` added)
  - CLI checks: `--dry-run --tool-mode`, `--bench --dry-run`, `--stats` exited `0`
  - Local provider: `config/sub0_local_provider.json` (`http://127.0.0.1:8080/v1`, Main PC loopback)

## Settled Decisions (do not relitigate)
- Fail-closed `$0.00` allowlist (`PaidModelBlockedError`), enforcing `GOOGLE_GENAI_USE_VERTEXAI=FALSE`, and restricting local endpoints to loopback/RFC1918 via `validate_local_qwen4_endpoint()`.
- Active `$0.00` model slugs: `gemini-4-hydrogen` (root), `openai/qwen4-7900xtx` (`http://127.0.0.1:8080/v1` local fallback / `--local`), `groq/openai/gpt-oss-20b` (Groq), `openrouter/openrouter/free` (OpenRouter), `ollama_chat/gpt-oss:20b` (local loopback Ollama `AgentTool`).
- `src/sub0/` is the sole active package.

## Active Files
- `pyproject.toml`, `.gitignore`, `LICENSE`, `README.md`, `.github/workflows/ci.yml`
- `config/sub0_local_provider.json` — Main PC loopback provider (`127.0.0.1:8080/v1`)
- `src/sub0/`, `examples/`, `tests/`

## Open Blockers
- None

## Exact Next Step
- Re-install editable package (`.\.venv\Scripts\python.exe -m pip install --no-deps --no-build-isolation -e .`) if you want `sub0-mcp.exe` in `.venv\Scripts\`, then review `git diff` and commit when ready. Run live `sub0 --local` / `--bench` after confirming authenticated Qwen4 `GET /v1/models`.
