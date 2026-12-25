# Sub0 & Local AI Ports and Bind Addresses

Wave 0 ID: **0264**.

| Port | Service | Bind Address | Auth | Notes |
|---|---|---|---|---|
| `8080` | `llama-server.exe` (Qwen4 7900 XTX) | `0.0.0.0` (firewall-restricted) | `LLAMA_API_KEY` env var | No `--api-key` CLI arg; `ggml-rpc` disabled. |
| `8081` | Qwen4 Dashboard | `127.0.0.1` | Loopback only | Local status & profile switch. |
| `8787` | Command Center Hub | `127.0.0.1` | Loopback + Origin + CSRF token | Pure stdlib `http.server`. |
| `8788` | Command Center Mobile Gateway | `127.0.0.1` / Tailscale CGNAT | Bearer + `X-Command-Token` | Locks read-only, `/kiosk` GET-only. |
| `11434` | Ollama (optional local fallback) | `127.0.0.1` | Loopback only | Enforced by `ALLOWED_OLLAMA_HOSTS`. |
| `STDIO` | `sub0-mcp` | Local stdio pipe | Process boundary | Zero network socket opened. |
