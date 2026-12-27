"""Wave 3 Batch 41: Sub0 scrubbed /demo payload, energy CSV, monthly report, Tundra log, maintenance & EG4 sim.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 3 IDs: 998, 1336, 1407, 1452, 1489, 1495.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from typing import Any, Iterable

_PRIVATE_DEMO_KEYS = {"pc_temps", "tokens", "api_key", "secret", "personal_notes", "tailscale_ip"}


def scrub_demo_payload(overnight_payload: dict[str, Any]) -> dict[str, Any]:
    """Return sanitized /demo view stripping private PC temps, tokens & notes (ID 998)."""
    return {k: v for k, v in overnight_payload.items() if str(k).lower() not in _PRIVATE_DEMO_KEYS}


def export_hvac_energy_csv(monthly_rows: Iterable[dict[str, Any]]) -> str:
    """Export 12-month LEC utility summary CSV for pre-listing buyers (ID 1336)."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["month", "kwh", "usd"])
    writer.writeheader()
    for r in monthly_rows:
        writer.writerow({"month": r.get("month", ""), "kwh": r.get("kwh", 0), "usd": r.get("usd", 0)})
    return buf.getvalue()


def render_monthly_home_report_md(*, month: str, uptime_pct: float, total_kwh: float, bill_usd: float) -> str:
    """Clean Markdown monthly home uptime and LEC energy recap (ID 1407)."""
    return (
        f"# Monthly Home Report ({month})\n"
        f"- Uptime: {uptime_pct:.2f}%\n"
        f"- Energy Used: {total_kwh:.1f} kWh\n"
        f"- LEC Bill: ${bill_usd:.2f}\n"
    )


def init_tundra_maintenance_table(conn: sqlite3.Connection) -> None:
    """Create 2006 Tundra maintenance log table in context_bus (ID 1452)."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tundra_maintenance ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, date_iso TEXT NOT NULL, "
        "mileage INTEGER NOT NULL, item TEXT NOT NULL, notes TEXT DEFAULT '')"
    )
    conn.commit()


def log_tundra_service(conn: sqlite3.Connection, *, date_iso: str, mileage: int, item: str, notes: str = "") -> int:
    """Insert oil change, recall check, or mileage note for 2006 Tundra (ID 1452)."""
    cur = conn.execute(
        "INSERT INTO tundra_maintenance (date_iso, mileage, item, notes) VALUES (?, ?, ?, ?)",
        (str(date_iso), int(mileage), str(item), str(notes)),
    )
    conn.commit()
    return int(cur.lastrowid or 0)


def due_seasonal_maintenance(tasks: Iterable[dict[str, Any]], *, days_ahead: int = 7) -> list[dict[str, Any]]:
    """Surface upcoming filter/gutter/HVAC tasks due within window without spamming (ID 1489)."""
    return [t for t in tasks if 0 <= int(t.get("days_until_due", 999)) <= int(days_ahead) and not t.get("done", False)]


def simulate_eg4_telemetry(*, hour_of_day: int, enabled: bool = False) -> dict[str, Any]:
    """Offline synthetic EG4 FlexBOSS21/GridBOSS telemetry behind SIMULATE_EG4=true (ID 1495)."""
    if not enabled:
        return {"simulated": False, "active": False}
    h = int(hour_of_day) % 24
    solar_w = max(0.0, 6200.0 * (1.0 - abs(h - 13) / 6.0)) if 7 <= h <= 19 else 0.0
    soc_pct = 45.0 + (solar_w / 6200.0) * 50.0
    return {
        "simulated": True,
        "active": True,
        "inverter": "EG4_FlexBOSS21",
        "pv_watts": round(solar_w, 1),
        "battery_soc_pct": round(soc_pct, 1),
        "grid_watts": round(max(0.0, 1400.0 - solar_w), 1),
    }
