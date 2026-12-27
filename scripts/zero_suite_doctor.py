#!/usr/bin/env python3
"""Zero-Suite Doctor v2 — comprehensive health, contract, port, and Qwen4 diagnostic.

Read-only, zero paid API calls, zero secret reads.
Outputs:
- Structured JSON report (`_blueprints/doctor_report.json` by default)
- Clean Markdown health summary across all 6 repos (with `--markdown` or `--write-report`)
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
DEFAULT_REPORT_JSON = SCRATCH_ROOT / "_blueprints" / "doctor_report.json"
DEFAULT_REPORT_MD = SCRATCH_ROOT / "_blueprints" / "doctor_report.md"

CHECK_REPOS: tuple[str, ...] = (
    "Sub0",
    "zero-cost-orchestrator",
    "Touch0",
    "Vehicle0",
    "resume-builder",
    "research-pilot",
)
CHECK_PORTS: tuple[tuple[str, int], ...] = (
    ("command_center_desktop", 8787),
    ("mobile_kiosk_gateway", 8788),
    ("alexa_readonly_funnel", 8789),
    ("govee_local_bridge", 8765),
    ("qwen4_local_llm", 8080),
    ("lhm_sensors", 8085),
    ("eufy_bridge_ro", 3000),
)
# Wave 3 Epic 44 CVE & minimum version floors (offline policy manifest)
CVE_VERSION_FLOORS: dict[str, str] = {
    "home_assistant_core": ">=2026.12.2",
    "go2rtc": ">=v1.11.0",
    "eufy_mega_security": ">=v0.1.317",
    "tailscale": ">=v1.106.5",
    "llama_cpp": ">=b12658",
}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TAILSCALE_WINDOWS_FALLBACK = r"C:\Program Files\Tailscale\tailscale.exe"


def probe_port(port: int, timeout: float = 0.25, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _detect_tailscale_ipv4(timeout: float = 1.5) -> str | None:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = NO_WINDOW
    candidates = ["tailscale"]
    if os.name == "nt":
        candidates.append(TAILSCALE_WINDOWS_FALLBACK)
    for exe in candidates:
        try:
            proc = subprocess.run([exe, "ip", "-4"], **kwargs)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            ip = line.strip()
            if ip.startswith("100.") and ip.count(".") == 3:
                return ip
    return None


def _is_qwen4_paused(
    sentinel_path: Path | None = None,
    *,
    now: datetime | None = None,
) -> bool:
    path = (
        SCRATCH_ROOT / "qwen4-server-7900xtx" / ".qwen4_paused"
        if sentinel_path is None
        else sentinel_path
    )
    if not path.is_file():
        return False
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError:
        return True
    if raw.startswith("{"):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return True
        if isinstance(payload, dict):
            expires_raw = payload.get("expires_at_utc")
            if isinstance(expires_raw, str) and expires_raw.strip():
                try:
                    exp_dt = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                    current = datetime.now(timezone.utc) if now is None else now
                    if current.tzinfo is None:
                        current = current.replace(tzinfo=timezone.utc)
                    return current < exp_dt
                except ValueError:
                    return True
    return True


def probe_qwen4_health(timeout: float = 0.5) -> dict[str, Any]:
    if _is_qwen4_paused():
        return {"online": False, "paused": True, "reason": "paused_flag"}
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


def render_markdown_summary(report: dict[str, Any]) -> str:
    drift_val = report.get("contract_drift_errors")
    drift_display = "—" if drift_val is None else drift_val
    lines = [
        "# Zero-Suite Doctor v3 Health Summary",
        "",
        f"- **Checked (UTC):** `{report.get('checked_utc')}`",
        f"- **Overall:** `{'PASS' if report.get('ok') else 'WARN'}`",
        f"- **Spend Cap:** `$0.00`",
        f"- **Brand Kit Ready:** `{report.get('brand_kit_ready')}`",
        f"- **Contract Drift Errors:** `{drift_display}`",
        "",
        "## Repositories (6)",
        "",
        "| Repo | Branch | HEAD | Dirty | Pillar Manifest |",
        "| :--- | :--- | :--- | ---: | :--- |",
    ]
    for r in report.get("repos") or []:
        pm = "YES" if r.get("zero_pillar_manifest") else "—"
        lines.append(
            f"| `{r.get('repo')}` | `{r.get('branch', '—')}` | `{r.get('head', '—')}` | {r.get('dirty_files', '—')} | {pm} |"
        )
    lines.extend([
        "",
        "## CVE Version Floors",
        "",
        "| Component | Minimum Floor |",
        "| :--- | :--- |",
    ])
    for comp, floor in (report.get("cve_version_floors") or {}).items():
        lines.append(f"| `{comp}` | `{floor}` |")
    lines.extend([
        "",
        "## Local Ports",
        "",
        "| Service | Status |",
        "| :--- | :--- |",
    ])
    for name, up in (report.get("ports") or {}).items():
        lines.append(f"| `{name}` | {'ONLINE' if up else 'OFFLINE'} |")
    if "validators" in report:
        lines.extend(["", "## Validators", ""])
        for name, res in report["validators"].items():
            lines.append(f"- `{name}`: {'PASS' if res.get('ok') else 'FAIL'}")
    lines.append("")
    return "\n".join(lines)


def _check_pillar_manifest(name: str) -> bool:
    return (SCRATCH_ROOT / name / "zero_pillar.json").is_file()


def _check_json_gate(path: Path, validator_fn: Any) -> dict[str, Any]:
    if not path.is_file():
        return {"present": False, "ok": False, "reason": "missing"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ok, summary = validator_fn(data)
        return {"present": True, "ok": bool(ok), "summary": summary}
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return {"present": True, "ok": False, "reason": type(exc).__name__}


def _check_apk_budget(budget_mb: float = 5.5) -> dict[str, Any]:
    apk = SCRATCH_ROOT / "Touch0" / "app" / "build" / "outputs" / "apk" / "sideload" / "app-sideload.apk"
    if not apk.is_file():
        return {"present": False, "ok": False, "budget_mb": budget_mb}
    mb = round(apk.stat().st_size / (1024.0 * 1024.0), 2)
    return {"present": True, "ok": mb <= budget_mb, "sideload_mb": mb, "budget_mb": budget_mb}


def _read_contract_drift_errors(graph_path: Path) -> int | None:
    if not graph_path.is_file():
        return None
    try:
        data = json.loads(graph_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    val = data.get("drift_errors")
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    return None


def run_doctor(*, include_validators: bool = False) -> dict[str, Any]:
    repos = []
    for r in CHECK_REPOS:
        info = inspect_repo(r)
        info["zero_pillar_manifest"] = _check_pillar_manifest(r)
        repos.append(info)
    ts_ip = _detect_tailscale_ipv4()
    ports: dict[str, bool] = {}
    for label, port in CHECK_PORTS:
        up = probe_port(port)
        if not up and label == "mobile_kiosk_gateway" and ts_ip:
            up = probe_port(port, host=ts_ip)
        ports[label] = up
    brand_dir = SCRATCH_ROOT / "_blueprints" / "zero-brand-kit"
    brand_ok = (brand_dir / "zero_brand_showcase.html").is_file() and (brand_dir / "zero_tokens.css").is_file()
    bp = SCRATCH_ROOT / "_blueprints"
    contract_graph_path = bp / "contract_graph.json"
    contract_drift_errors = _read_contract_drift_errors(contract_graph_path)
    v4_gates = {
        "fuzz_100k": _check_json_gate(
            bp / "fuzz_100k_report.json",
            lambda d: (d.get("ok") is True and d.get("total_cases") == 100000 and d.get("crashes") == 0, f"{d.get('total_cases')} cases, {d.get('crashes')} crashes"),
        ),
        "mutation_audit": _check_json_gate(
            bp / "mutation_audit_report.json",
            lambda d: (d.get("ok") is True and d.get("kill_rate_pct") == 100.0, f"{d.get('killed_mutants')}/{d.get('total_mutants')} killed ({d.get('kill_rate_pct')}%)"),
        ),
        "contract_graph": _check_json_gate(
            contract_graph_path,
            lambda d: (d.get("ok") is True and d.get("drift_errors") == 0, f"{d.get('node_count')} nodes, {d.get('drift_errors')} drift"),
        ),
        "touch0_apk_budget": _check_apk_budget(5.5),
    }
    report: dict[str, Any] = {
        "version": "3.0.0",
        "doctor_v4_version": "4.0.0",
        "ok": all(r["exists"] for r in repos) and brand_ok,
        "checked_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repos": repos,
        "ports": ports,
        "cve_version_floors": dict(CVE_VERSION_FLOORS),
        "qwen4_health_500ms": probe_qwen4_health(timeout=0.5),
        "brand_kit_ready": brand_ok,
        "v4_omega_gates": v4_gates,
        "spend_cap_usd": 0.0,
    }
    if contract_drift_errors is not None:
        report["contract_drift_errors"] = contract_drift_errors
    if include_validators:
        cc = SCRATCH_ROOT / "Sub0" / "scripts"
        validators: dict[str, Any] = {}
        val_kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": 20.0,
            "check": False,
        }
        if os.name == "nt":
            val_kwargs["creationflags"] = NO_WINDOW
        for script_name in (
            "validate_tasks.py",
            "validate_contracts.py",
            "validate_ha_artifacts.py",
            "verify_ports_and_invariants.py",
        ):
            sp = cc / script_name
            if not sp.is_file():
                validators[script_name] = {"ok": False, "error": "missing"}
                continue
            proc = subprocess.run([sys.executable, str(sp)], **val_kwargs)
            validators[script_name] = {"ok": proc.returncode == 0, "exit_code": proc.returncode}
        report["validators"] = validators
        report["ok"] = bool(report["ok"]) and all(v["ok"] for v in validators.values())
    report["markdown_summary"] = render_markdown_summary(report)
    return report


def write_doctor_reports(report: dict[str, Any], *, json_path: Path = DEFAULT_REPORT_JSON, md_path: Path = DEFAULT_REPORT_MD) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_payload = {k: v for k, v in report.items() if k != "markdown_summary"}
    json_path.write_text(json.dumps(json_payload, indent=2), encoding="utf-8")
    md_path.write_text(str(report.get("markdown_summary") or render_markdown_summary(report)), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    with_val = "--validators" in args
    want_md = "--markdown" in args
    want_write = "--write-report" in args or "--no-write" not in args
    report = run_doctor(include_validators=with_val)
    if want_write:
        write_doctor_reports(report)
    if want_md:
        print(report["markdown_summary"])
    else:
        print(json.dumps({k: v for k, v in report.items() if k != "markdown_summary"}, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
