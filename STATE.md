# Project State

## Objective
- Build and launch **Sub0** (`src/sub0/`), a local, strictly `$0.00` Google ADK multi-model orchestrator on Windows with fail-closed allowlists, `GOOGLE_GENAI_USE_VERTEXAI=FALSE` enforcement, loopback-only local providers (`qwen4-7900xtx` / Ollama), token/rate caps, transient `429`/`503` retry + fallback logic, local JSONL telemetry, `--stats` reporting, safe read-only `--file` input, and `--task` workflow routing.

## Current State
- **Phase:** Wave 5 merged on `main` (`dirty=0`) — cross-repo rename paths aligned to `Sub0`, `Touch0`, `Vehicle0`, plus read-only HA API health probe via CredMan, circuit router, supply-chain guard, DAG scheduler, AST contract compiler, replay faults, and Doctor v4 omega gates.
- **Last Checked:** 2026-12-26
  - `scripts/zero_suite_doctor.py`: `ok: true` (v4 omega gates 4/4 green; Tailscale `:8788` probe & Qwen4 pause awareness added)
  - Local provider: `config/sub0_local_provider.json` (`http://127.0.0.1:8080/v1`, Main PC loopback; currently paused via `qwen4-server-7900xtx/.qwen4_paused`)

## Settled Decisions (do not relitigate)
- Fail-closed `$0.00` allowlist (`PaidModelBlockedError`), enforcing `GOOGLE_GENAI_USE_VERTEXAI=FALSE`, and restricting local endpoints to loopback/RFC1918 via `validate_local_qwen4_endpoint()`.
- Active `$0.00` model slugs: `gemini-4-hydrogen` (root), `openai/qwen4-7900xtx` (`http://127.0.0.1:8080/v1` local fallback / `--local`), `groq/openai/gpt-oss-20b` (Groq), `openrouter/openrouter/free` (OpenRouter), `ollama_chat/gpt-oss:20b` (local loopback Ollama `AgentTool`).
- `src/sub0/` is the sole active package.

## Active Files
- `pyproject.toml`, `.gitignore`, `LICENSE`, `README.md`, `.github/workflows/ci.yml`
- `config/sub0_local_provider.json` — Main PC loopback provider (`127.0.0.1:8080/v1`)
- `scripts/zero_suite_doctor.py`, `src/sub0/`, `examples/`, `tests/`

## Open Blockers
- None

## Exact Next Step
- Ready for Wave 6 or live `sub0 --local` / `--bench` after removing `.qwen4_paused` and confirming authenticated Qwen4 `GET /v1/models`.
