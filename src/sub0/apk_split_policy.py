"""Wave 9: Touch0 Sideload APK Budget & Split-Flavor Policy (<= 5.5 MB hard cap, 5.3 MB split trigger).

Pure stdlib helper used by CLI/CI/overnight runners to decide when Touch0 should
stay as a single unified sideload APK (`touch0.apk`) vs split into device-flavor
APKs (`touch0-fold8.apk` + `touch0-kiosk.apk`) via `-PenableDeviceFlavors=true`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

APK_SPLIT_TRIGGER_BYTES = int(5.3 * 1024 * 1024)  # 5,557,452 bytes
APK_HARD_CAP_BYTES = int(5.5 * 1024 * 1024)  # 5,767,168 bytes
SPLIT_GRADLE_COMMAND = (
    r".\gradlew.bat -PenableDeviceFlavors=true assembleFold8Sideload assembleKioskSideload --no-daemon"
)
UNIFIED_GRADLE_COMMAND = r".\gradlew.bat assembleSideload --no-daemon"


@dataclass(frozen=True)
class ApkSplitDecision:
    apk_bytes: int
    apk_mb: float
    hard_cap_ok: bool
    split_required: bool
    headroom_to_cap_kb: float
    headroom_to_split_kb: float
    mode: str
    recommended_command: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "apk_bytes": self.apk_bytes,
            "apk_mb": self.apk_mb,
            "hard_cap_bytes": APK_HARD_CAP_BYTES,
            "split_trigger_bytes": APK_SPLIT_TRIGGER_BYTES,
            "hard_cap_ok": self.hard_cap_ok,
            "split_required": self.split_required,
            "headroom_to_cap_kb": self.headroom_to_cap_kb,
            "headroom_to_split_kb": self.headroom_to_split_kb,
            "mode": self.mode,
            "recommended_command": self.recommended_command,
        }


def evaluate_apk_split_policy(apk_bytes: int) -> ApkSplitDecision:
    """Evaluate a sideload APK byte size against the 5.3 MB split trigger and 5.5 MB hard cap."""
    size = max(0, int(apk_bytes))
    mb = round(size / (1024 * 1024), 3)
    hard_ok = size <= APK_HARD_CAP_BYTES
    split_req = size >= APK_SPLIT_TRIGGER_BYTES
    headroom_cap_kb = round((APK_HARD_CAP_BYTES - size) / 1024.0, 1)
    headroom_split_kb = round((APK_SPLIT_TRIGGER_BYTES - size) / 1024.0, 1)
    if not hard_ok:
        mode = "over_hard_cap_split_mandatory"
        cmd = SPLIT_GRADLE_COMMAND
    elif split_req:
        mode = "split_recommended"
        cmd = SPLIT_GRADLE_COMMAND
    else:
        mode = "unified_ok"
        cmd = UNIFIED_GRADLE_COMMAND
    return ApkSplitDecision(
        apk_bytes=size,
        apk_mb=mb,
        hard_cap_ok=hard_ok,
        split_required=split_req,
        headroom_to_cap_kb=headroom_cap_kb,
        headroom_to_split_kb=headroom_split_kb,
        mode=mode,
        recommended_command=cmd,
    )


def evaluate_apk_file(apk_path: Path) -> dict[str, Any]:
    """Inspect a staged sideload APK file on disk without modifying it."""
    if not apk_path.is_file():
        return {
            "exists": False,
            "path": str(apk_path),
            "hard_cap_ok": False,
            "split_required": False,
            "mode": "missing_apk",
            "recommended_command": UNIFIED_GRADLE_COMMAND,
        }
    dec = evaluate_apk_split_policy(apk_path.stat().st_size)
    out = dec.to_dict()
    out["exists"] = True
    out["path"] = str(apk_path)
    return out
