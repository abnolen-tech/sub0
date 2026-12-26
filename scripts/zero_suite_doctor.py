#!/usr/bin/env python3
"""Zero-Suite Doctor — single-pass health, contract, and port diagnostic.

Read-only, zero paid API calls, zero secret reads.
Checks:
  1. Workspace repositories & active git branches
  2. Local daemon port bindings (:8787, :8788, :8080, :8085, :3000)
  3. Qwen4 500ms GET /health loopback probe (trust_env=False / NO_PROXY)
  4. Zero-Series brand kit asset integrity
  5. Optional command-center validator scripts (validate_tasks, validate_contracts, validate_ha_artifacts)
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRATCH_ROOT = Path(r"C:\Users\1\.gemini\antigravity\scratch")
CHECK_REPOS: tuple[str, ...] = (
    "command-center",
    "zero-cost-orchestrator",
    "fold-touch-agent",
    "CarBuyingAI",
    "resume-builder",
    "research-pilot",
)
CHECK_PORTS: tuple[tuple[str, int], ...] = (
    ("command_center_desktop", 8787),
    ("mobile_kiosk_gateway", 8788),
    ("qwen4_local_llm", 8080),
    ("lhm_sensors", 8085),
    ("eufy_bridge_ro", 3000),
)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def probe_port(port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_qwen4_health(timeout: float = 0.5) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request("http://127.0.0.1:8080/health", method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            return {"online": int(resp.status) == 200, "http_status": int(resp.status)}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"online": False, "reason": type(exc).__name__}


def inspect_repo(name: str) -> dict[str, Any]:
    path = SCRATCH_ROOT / name
    info: dict[str, Any] = {"repo": name, "exists": path.is_dir()}
    if not path.is_dir():
        return info
    if not (path / ".git").exists():
        info["git"] = False
        return info
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": 4.0,
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = NO_WINDOW
    b = subprocess.run(["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"], **kwargs)
    h = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"], **kwargs)
    s = subprocess.run(["git", "-C", str(path), "status", "--short"], **kwargs)
    info.update(
        {
            "git": True,
            "branch": b.stdout.strip() if b.returncode == 0 else "unknown",
            "head": h.stdout.strip() if h.returncode == 0 else "unknown",
            "dirty_files": len([ln for ln in s.stdout.splitlines() if ln.strip()]) if s.returncode == 0 else -1,
        }
    )
    return info


def run_doctor(*, include_validators: bool = False) -> dict[str, Any]:
    repos = [inspect_repo(r) for r in CHECK_REPOS]
    ports = {label: probe_port(port) for label, port in CHECK_PORTS}
    brand_dir = SCRATCH_ROOT / "_blueprints" / "zero-brand-kit"
    brand_ok = (brand_dir / "zero_brand_showcase.html").is_file() and (brand_dir / "zero_tokens.css").is_file()
    report: dict[str, Any] = {
        "ok": all(r["exists"] for r in repos) and brand_ok,
        "checked_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repos": repos,
        "ports": ports,
        "qwen4_health_500ms": probe_qwen4_health(timeout=0.5),
        "brand_kit_ready": brand_ok,
        "spend_cap_usd": 0.0,
    }
    if include_validators:
        cc = SCRATCH_ROOT / "command-center" / "scripts"
        validators: dict[str, Any] = {}
        for script_name in ("validate_tasks.py", "validate_contracts.py", "validate_ha_artifacts.py"):
            sp = cc / script_name
            if not sp.is_file():
                validators[script_name] = {"ok": False, "error": "missing"}
                continue
            proc = subprocess.run(
                [sys.executable, str(sp)],
                capture_output=True,
                text=True,
                timeout=15.0,
                check=False,
            )
            validators[script_name] = {"ok": proc.returncode == 0, "exit_code": proc.returncode}
        report["validators"] = validators
        report["ok"] = bool(report["ok"]) and all(v["ok"] for v in validators.values())
    return report


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    with_val = "--validators" in args
    report = run_doctor(include_validators=with_val)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
