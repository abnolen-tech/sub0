"""Wave 1 Batch 17 Sub0 device counts, AIO pump RPM fix, /dad-help & Eufy battery reminder.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 685, 686, 687 (README), 708, 709.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any, Iterable, Mapping

# ID 685: Baseline total smart-home device count.
EXPECTED_DEVICES_TOTAL: int = 37
# ID 709: Weekly Eufy low-battery reminder cooldown (7 days).
EUFY_BATTERY_LOW_PCT: int = 20
EUFY_REMINDER_COOLDOWN_SEC: float = 7.0 * 24.0 * 3600.0


def summarize_device_counts(
    devices: Iterable[Mapping[str, Any]],
    *,
    expected_total: int = EXPECTED_DEVICES_TOTAL,
) -> dict[str, Any]:
    """Expose devices_online / devices_total summary at top of /overnight (ID 685)."""
    items = list(devices)
    total = len(items) if items else int(expected_total)
    online = sum(1 for d in items if bool(d.get("online")))
    return {
        "devices_online": online,
        "devices_total": total,
        "devices_offline": max(0, total - online),
        "summary": f"{online}/{total}",
    }


def correct_arctic_lf3_pump_rpm(raw_rpm: int | float | None) -> dict[str, Any]:
    """Apply 2x tachometer correction for ARCTIC Liquid Freezer III 420 pump (ID 686)."""
    if raw_rpm is None or isinstance(raw_rpm, bool) or raw_rpm < 0:
        return {"raw_rpm": None, "corrected_rpm": None, "factor": 2}
    raw_val = int(round(float(raw_rpm)))
    return {
        "raw_rpm": raw_val,
        "corrected_rpm": raw_val * 2,
        "factor": 2,
    }


def load_dad_help_payload(json_path: str | pathlib.Path | None = None) -> dict[str, Any]:
    """Load versioned /dad-help JSON shared by Kiosk, Web & printed card (ID 708)."""
    target = (
        pathlib.Path(json_path)
        if json_path is not None
        else pathlib.Path(__file__).resolve().parents[2] / "docs" / "dad_help.json"
    )
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "steps" not in data or not isinstance(data["steps"], list):
        raise ValueError("Invalid dad_help.json schema")
    return data


class EufyLowBatteryReminder:
    """Emit a single non-repeating weekly reminder when a Eufy device drops <20% (ID 709)."""

    def __init__(
        self,
        *,
        threshold_pct: int = EUFY_BATTERY_LOW_PCT,
        cooldown_sec: float = EUFY_REMINDER_COOLDOWN_SEC,
    ) -> None:
        self.threshold_pct = int(threshold_pct)
        self.cooldown_sec = float(cooldown_sec)
        self._last_sent: dict[str, float] = {}

    def check(self, device_name: str, battery_pct: int, now_epoch_sec: float) -> dict[str, Any]:
        dev = str(device_name or "").strip()
        pct = max(0, min(100, int(battery_pct)))
        if pct >= self.threshold_pct:
            return {"notify": False, "device": dev, "battery_pct": pct, "reason": "ok"}
        last = self._last_sent.get(dev)
        if last is not None and (float(now_epoch_sec) - last) < self.cooldown_sec:
            return {"notify": False, "device": dev, "battery_pct": pct, "reason": "cooldown"}
        self._last_sent[dev] = float(now_epoch_sec)
        return {
            "notify": True,
            "device": dev,
            "battery_pct": pct,
            "message": f"Recharge {dev} ({pct}% remaining)",
        }
