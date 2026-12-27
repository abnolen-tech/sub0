"""Full Zero-Suite Health Snapshot ($0.00, read-only, zero secrets)."""

from __future__ import annotations

import hashlib
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

DEFAULT_SCRATCH_ROOT = Path(r"C:\Users\1\.gemini\antigravity\scratch")
APK_SIZE_BUDGET_MB = 5.5

SERVICE_ENDPOINTS: tuple[tuple[str, str, int], ...] = (
    ("qwen4_8080", "127.0.0.1", 8080),
    ("lhm_8085", "127.0.0.1", 8085),
    ("sub0_desktop_8787", "127.0.0.1", 8787),
    ("sub0_mobile_8788", "127.0.0.1", 8788),
    ("haos_80", "192.168.1.192", 80),
    ("haos_observer_4357", "192.168.1.192", 4357),
)


def _tcp_probe(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _is_qwen4_paused(scratch_root: Path) -> bool:
    return (
        (scratch_root / ".qwen4_paused").is_file()
        or (scratch_root / "qwen4-server-7900xtx" / ".qwen4_paused").is_file()
    )


def _inspect_staged_apk(scratch_root: Path) -> dict[str, Any]:
    apk_path = scratch_root / "Sub0" / "static" / "downloads" / "touch0.apk"
    if not apk_path.is_file():
        return {"present": False, "size_mb": None, "within_budget": False, "sha256": None}
    raw = apk_path.read_bytes()
    size_mb = round(len(raw) / (1024 * 1024), 2)
    digest = hashlib.sha256(raw).hexdigest()
    return {
        "present": True,
        "size_mb": size_mb,
        "within_budget": size_mb <= APK_SIZE_BUDGET_MB,
        "sha256": digest,
    }


def _check_vehicle0_dry_run(scratch_root: Path) -> bool:
    candidate = scratch_root / "Vehicle0" / "src" / "tcost_matrix.py"
    if not candidate.is_file():
        return False
    text = candidate.read_text(encoding="utf-8", errors="replace")
    return "DRY_RUN = True" in text


def collect_full_health_snapshot(
    scratch_root: Path | None = None,
    *,
    probe_fn: Callable[[str, int], bool] | None = None,
) -> dict[str, Any]:
    """Collect a sanitized, zero-secret health snapshot across Zero-Suite."""
    root = scratch_root or DEFAULT_SCRATCH_ROOT
    probe = probe_fn or _tcp_probe

    qwen_paused = _is_qwen4_paused(root)
    services: dict[str, dict[str, Any]] = {}
    online_count = 0
    for name, host, port in SERVICE_ENDPOINTS:
        is_up = bool(probe(host, port))
        if is_up:
            online_count += 1
        entry: dict[str, Any] = {"host": host, "port": port, "online": is_up}
        if name == "qwen4_8080":
            entry["paused"] = qwen_paused
        services[name] = entry

    apk = _inspect_staged_apk(root)
    v0_dry_run = _check_vehicle0_dry_run(root)

    if online_count == len(SERVICE_ENDPOINTS) and apk["within_budget"] and v0_dry_run:
        overall = "HEALTHY"
    elif qwen_paused and not services["qwen4_8080"]["online"] and online_count >= len(SERVICE_ENDPOINTS) - 1:
        overall = "HEALTHY_QWEN_PAUSED"
    elif online_count > 0:
        overall = "DEGRADED"
    else:
        overall = "OFFLINE"

    return {
        "schema": "zero_suite_health_snapshot_v1",
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "overall_status": overall,
        "services_online": online_count,
        "services_total": len(SERVICE_ENDPOINTS),
        "qwen4_paused": qwen_paused,
        "services": services,
        "touch0_apk": apk,
        "vehicle0_dry_run_verified": v0_dry_run,
        "spend_usd": 0.0,
    }


def format_health_snapshot_table(snapshot: dict[str, Any]) -> str:
    """Render a compact human-readable terminal table for --health-snapshot."""
    lines = [
        f"Zero-Suite Full Health Snapshot [{snapshot['overall_status']}] ({snapshot['checked_at_utc']})",
        "-" * 68,
        f"{'Service':<22} {'Endpoint':<22} {'State'}",
        "-" * 68,
    ]
    for name, info in snapshot["services"].items():
        state = "ONLINE" if info["online"] else ("PAUSED" if info.get("paused") else "OFFLINE")
        lines.append(f"{name:<22} {info['host']}:{info['port']:<14} {state}")
    apk = snapshot["touch0_apk"]
    apk_line = (
        f"{apk['size_mb']} MB (<= {APK_SIZE_BUDGET_MB} MB: {apk['within_budget']}, sha256:{str(apk['sha256'])[:12]})"
        if apk["present"]
        else "MISSING"
    )
    lines.append("-" * 68)
    lines.append(f"Touch0 APK : {apk_line}")
    lines.append(f"Vehicle0   : DRY_RUN={'VERIFIED' if snapshot['vehicle0_dry_run_verified'] else 'UNVERIFIED'}")
    lines.append(f"Spend      : ${snapshot['spend_usd']:.2f}")
    return "\n".join(lines)
