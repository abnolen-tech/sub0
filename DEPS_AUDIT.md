# Sub0 Dependency & CVE Audit

Wave 0 IDs covered: **0269**, **0398**.

Verified in `zero-cost-orchestrator\.venv` (2026-12-24):

- `orjson`: **NOT_INSTALLED** (zero CVE exposure; stdlib `json` used).
- `llama-cpp-python`: **NOT_INSTALLED** (inference runs via standalone `llama-server.exe` build `13267`).
- `fastapi`: `0.165.2` (transitive via `google-adk`; Sub0 itself exposes no HTTP server).
- `starlette`: `1.10.0`
- `jinja2`: `3.1.6`
- `pydantic`: `2.14.4`
- `httpx`: `0.29.0`
- `litellm`: `1.112.2`
- `google-adk`: `2.16.0`
