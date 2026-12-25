"""Tests for Wave 3 Batch 41 Sub0 future/pre-listing features (6 Ready-Now items)."""

from __future__ import annotations

import sqlite3

from sub0.wave3_batch41_future import (
    due_seasonal_maintenance,
    export_hvac_energy_csv,
    init_tundra_maintenance_table,
    log_tundra_service,
    render_monthly_home_report_md,
    scrub_demo_payload,
    simulate_eg4_telemetry,
)


def test_wave3_batch41_future() -> None:
    scrubbed = scrub_demo_payload({"outdoor_temp_f": 55, "tokens": "secret", "pc_temps": {"cpu": 70}})
    assert scrubbed == {"outdoor_temp_f": 55}

    csv_txt = export_hvac_energy_csv([{"month": "2026-12", "kwh": 900, "usd": 140.4}])
    assert "2026-12" in csv_txt and "140.4" in csv_txt

    md = render_monthly_home_report_md(month="2026-12", uptime_pct=99.8, total_kwh=910.0, bill_usd=142.0)
    assert "Monthly Home Report (2026-12)" in md

    conn = sqlite3.connect(":memory:")
    init_tundra_maintenance_table(conn)
    row_id = log_tundra_service(conn, date_iso="2026-12-25", mileage=185000, item="Oil Change")
    assert row_id == 1
    conn.close()

    due = due_seasonal_maintenance([
        {"task": "HVAC Filter", "days_until_due": 3, "done": False},
        {"task": "Gutter Clean", "days_until_due": 30, "done": False},
    ])
    assert len(due) == 1 and due[0]["task"] == "HVAC Filter"

    assert simulate_eg4_telemetry(hour_of_day=13, enabled=False)["active"] is False
    sim = simulate_eg4_telemetry(hour_of_day=13, enabled=True)
    assert sim["simulated"] is True and sim["pv_watts"] > 5000.0
