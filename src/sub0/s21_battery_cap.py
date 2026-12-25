"""S21 Ultra kiosk battery-cap webhook payload builder (30%-80%) (Master 1500 ID 168).

Pure stdlib helper. Zero live HTTP calls, zero .env/secret reads.
"""

from __future__ import annotations

import math
from typing import Any

LOW_PCT: float = 30.0
HIGH_PCT: float = 80.0


def evaluate_s21_battery_cap(
    battery_pct: float | int | None,
    *,
    temperature_c: float | None = None,
    webhook_path: str = "/api/webhook/s21_kiosk_charger",
    low_pct: float = LOW_PCT,
    high_pct: float = HIGH_PCT,
) -> dict[str, Any]:
    """Return HA charger plug decision (ON at <=30%, OFF at >=80%, else HOLD)."""
    if isinstance(battery_pct, bool) or not isinstance(battery_pct, (int, float)):
        return {"action": "ignore", "reason": "invalid_battery_pct", "ha_webhook_payload": None}
    pct = float(battery_pct)
    if not math.isfinite(pct) or not (0.0 <= pct <= 100.0):
        return {"action": "ignore", "reason": "out_of_range_battery_pct", "ha_webhook_payload": None}

    temp_val: float | None = None
    if not isinstance(temperature_c, bool) and isinstance(temperature_c, (int, float)) and math.isfinite(float(temperature_c)):
        temp_val = round(float(temperature_c), 1)

    if temp_val is not None and temp_val >= 45.0:
        action, reason = "turn_off", "thermal_cutoff_45c"
    elif pct >= float(high_pct):
        action, reason = "turn_off", "reached_high_cap"
    elif pct <= float(low_pct):
        action, reason = "turn_on", "reached_low_floor"
    else:
        action, reason = "hold", "within_hysteresis_band"

    return {
        "action": action,
        "reason": reason,
        "battery_pct": round(pct, 1),
        "temperature_c": temp_val,
        "low_pct": float(low_pct),
        "high_pct": float(high_pct),
        "webhook_path": webhook_path,
        "ha_webhook_payload": (
            {"device": "s21_ultra_kiosk", "action": action, "battery_pct": round(pct, 1), "temperature_c": temp_val}
            if action in {"turn_on", "turn_off"}
            else None
        ),
    }
