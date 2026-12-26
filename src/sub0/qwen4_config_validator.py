"""Qwen4 Vulkan Command-Line & Loopback Binding Validator (Wave 2 Epic 8).

Validates recommended RX 7900 XTX Vulkan flags:
- `-ctk q8_0`
- `-ctv q8_0`
- `--flash-attn auto`
- `-ot per_layer_token_embd=CPU`
And enforces strict `127.0.0.1` loopback binding on port `:8080` (rejecting `0.0.0.0` or LAN binds).
"""

from __future__ import annotations

import ipaddress
import shlex
from typing import Any

REQUIRED_FLAG_PAIRS: tuple[tuple[str, str], ...] = (
    ("-ctk", "q8_0"),
    ("-ctv", "q8_0"),
    ("--flash-attn", "auto"),
    ("-ot", "per_layer_token_embd=CPU"),
)


def _tokenize(command: str | list[str]) -> list[str]:
    if isinstance(command, list):
        return [str(t) for t in command]
    return shlex.split(str(command), posix=False)


def _find_flag_values(tokens: list[str], flag_names: tuple[str, ...]) -> list[str]:
    vals: list[str] = []
    for i, tok in enumerate(tokens):
        for name in flag_names:
            if tok == name and (i + 1) < len(tokens):
                vals.append(tokens[i + 1])
            elif tok.startswith(f"{name}="):
                vals.append(tok.split("=", 1)[1])
    return vals


def validate_qwen4_command(command: str | list[str], *, expected_port: int = 8080) -> dict[str, Any]:
    """Validate Qwen4 llama-server launch arguments for Vulkan flags and strict loopback binding."""
    tokens = _tokenize(command)
    issues: list[str] = []
    checks: dict[str, bool] = {}

    # 1. Check required Vulkan KV-cache / flash-attn / embedding flags
    for flag, expected in REQUIRED_FLAG_PAIRS:
        vals = _find_flag_values(tokens, (flag,))
        matched = any(v.strip().lower() == expected.lower() for v in vals)
        key = f"{flag} {expected}"
        checks[key] = matched
        if not matched:
            issues.append(f"Missing recommended Vulkan flag: {flag} {expected}")

    # 2. Check strict 127.0.0.1 loopback host binding
    hosts = _find_flag_values(tokens, ("--host", "-h"))
    if not hosts:
        checks["loopback_host"] = False
        issues.append("Missing explicit --host 127.0.0.1 binding.")
    else:
        host_val = hosts[-1].strip().strip('"').strip("'")
        is_loopback = False
        if host_val == "127.0.0.1":
            is_loopback = True
        elif host_val in {"0.0.0.0", "::", "*"}:
            is_loopback = False
        else:
            try:
                is_loopback = ipaddress.ip_address(host_val).is_loopback
            except ValueError:
                is_loopback = host_val.lower() == "localhost"
        checks["loopback_host"] = is_loopback
        if not is_loopback:
            issues.append(f"Insecure host binding {host_val!r}; Qwen4 must bind strictly to 127.0.0.1.")

    # 3. Check port
    ports = _find_flag_values(tokens, ("--port",))
    if not ports:
        checks["expected_port"] = False
        issues.append(f"Missing explicit --port {expected_port}.")
    else:
        port_ok = ports[-1].strip() == str(expected_port)
        checks["expected_port"] = port_ok
        if not port_ok:
            issues.append(f"Expected --port {expected_port}, got {ports[-1]!r}.")

    return {
        "ok": len(issues) == 0,
        "checks": checks,
        "issues": issues,
        "recommended_command_hint": (
            "llama-server --host 127.0.0.1 --port 8080 -ctk q8_0 -ctv q8_0 "
            "--flash-attn auto -ot per_layer_token_embd=CPU"
        ),
    }
