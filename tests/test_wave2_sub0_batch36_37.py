"""Tests for Wave 2 Batches 36 & 37 in Sub0 (47 Ready-Now items)."""

from __future__ import annotations

import datetime as dt
import pathlib

from sub0.wave2_batch36_ai_ops import (
    ClientVersionTracker,
    GamingPauseWindow,
    QueryResponseCache,
    TelemetrySample,
    TtftTracker,
    alexa_fallback_when_json_missing,
    build_alert_explainer_prompt,
    build_health_probe_spec,
    check_env_example_sync,
    check_sub0_package_layout,
    compute_ai_routing_split,
    evaluate_task_scheduler_exit_code,
    evaluate_vram_oom_watchdog,
    find_unused_routes,
    format_alexa_readonly_reply,
    format_power_and_cost,
    format_sse_token_event,
    httpx_pooling_policy,
    is_local_ai_quiet_hours,
    list_obsolete_scratch_candidates,
    load_prompt_template,
    summarize_windows_event_anomalies,
)
from sub0.wave2_batch37_db_telemetry import (
    RouteLatencyRingBuffer,
    compute_30d_uptime_sla,
    compute_govee_lan_cloud_ratio,
    export_sub0_notebook_markdown,
    find_forbidden_dashes,
    format_human_uptime,
    format_sub0_prometheus_metrics,
    index_home_manual,
    init_context_fts5,
    inspect_sqlite_bloat,
    open_optimized_sqlite,
    record_alert_fatigue,
    record_gemini_hub_heartbeat,
    record_overnight_thermal,
    search_context_fts5,
    snapshot_process_resources,
    summarize_govee_diagnostics,
    vacuum_into_temp,
)


def test_wave2_batch36_ai_ops() -> None:
    repo = pathlib.Path(__file__).resolve().parents[1]
    assert len(format_alexa_readonly_reply(" ".join(["ok"] * 30)).split()) == 20
    assert (repo / "docs" / "OFFLINE_BACKUP_CHECKLIST.md").exists()
    assert "refreshing" in alexa_fallback_when_json_missing(None)
    assert build_health_probe_spec()["interval_sec"] == 300
    assert summarize_windows_event_anomalies([{"level": "Error", "id": 1}, {"level": "Info", "id": 2}])["count"] == 1
    assert check_sub0_package_layout(repo)["has_init"] is True
    assert find_unused_routes(["/v1/ok", "/old"], ["/v1/ok"]) == ["/old"]
    assert check_env_example_sync(["FOO", "BAR"], "FOO=x\n") == ["BAR"]
    assert evaluate_task_scheduler_exit_code("Task", 1)["alert"] is True
    assert evaluate_task_scheduler_exit_code("Task", 267009)["alert"] is False
    assert format_sse_token_event("hi", event_id=1).startswith("id: 1\n")
    assert evaluate_vram_oom_watchdog(vram_used_pct=98.0, health_latency_ms=10)["http_status"] == 503

    vt = ClientVersionTracker()
    vt.record("fold8", "1.2.3")
    assert vt.snapshot()["fold8"] == "1.2.3"
    assert httpx_pooling_policy(target="haos")["http2"] is True
    s = TelemetrySample("cpu", 55.0, 1.0)
    assert s.value == 55.0 and not hasattr(s, "__dict__")
    assert load_prompt_template(repo)["version"] == "1.0.0"

    t = [0.0]
    gw = GamingPauseWindow(now_fn=lambda: t[0])
    gw.pause(hours=2.0)
    assert gw.is_paused() is True
    t[0] += 7201.0
    assert gw.is_paused() is False

    qc = QueryResponseCache(ttl_sec=60.0)
    assert qc.get_or_compute("Temp?", lambda _q: "70F")[1] is False
    assert qc.get_or_compute("temp?", lambda _q: "99F")[1] is True
    assert is_local_ai_quiet_hours(dt.datetime(2026, 12, 25, 23, 45)) is True
    assert compute_ai_routing_split(local_calls=98, openrouter_calls=2)["meets_target"] is True
    assert format_power_and_cost(78.0, 14.2)["monthly_display"] == "$14.20/mo"
    assert list_obsolete_scratch_candidates(["a.py", "scratch_test.py", "demo.ipynb"]) == ["demo.ipynb", "scratch_test.py"]

    ttft = TtftTracker()
    ttft.record(ttft_ms=180, tok_per_sec=42)
    assert ttft.summary()["avg_ttft_ms"] == 180.0
    assert "CPU spike" in build_alert_explainer_prompt("CPU spike", [{"metric": "cpu_c", "value": 91}])


def test_wave2_batch37_db_telemetry(tmp_path: pathlib.Path) -> None:
    db = tmp_path / "context_bus.db"
    conn = open_optimized_sqlite(db)
    init_context_fts5(conn)
    index_home_manual(conn, "LG_B4", "OLED pixel refresh cycle runs after four hours.")
    hits, elapsed = search_context_fts5(conn, "pixel")
    assert len(hits) == 1 and elapsed >= 0.0
    assert inspect_sqlite_bloat(conn)["page_count"] >= 1
    out_db = vacuum_into_temp(conn, tmp_path / "compact.db")
    assert out_db.exists()
    assert snapshot_process_resources(rss_mb=48.5, open_fds=12)["open_fds"] == 12
    assert summarize_govee_diagnostics([{"id": "g1", "transport": "bt", "rssi": -65, "firmware": "1.0"}])["bt_only_count"] == 1
    assert "30-Day Uptime SLA" in export_sub0_notebook_markdown(uptime_sla_pct=99.9, local_ai_pct=97.0, db_mb=4.2)
    assert compute_30d_uptime_sla(43200) == 100.0
    assert record_alert_fatigue(conn, "gpu_hot") == 1
    assert record_alert_fatigue(conn, "gpu_hot") == 2
    assert record_overnight_thermal(conn, "2026-12-25", [40.0, 50.0], 85.0)["avg_c"] == 45.0
    record_gemini_hub_heartbeat(conn, "morning_brief", "2026-12-25T12:00:00Z", "ok")
    rb = RouteLatencyRingBuffer()
    rb.record("/healthz", 4.0)
    rb.record("/healthz", 8.0)
    assert rb.stats("/healthz")["p95"] == 8.0
    assert compute_govee_lan_cloud_ratio(lan_calls=9, cloud_calls=1)["lan_pct"] == 90.0
    assert "sub0_qwen4_tok_per_sec 42.50" in format_sub0_prometheus_metrics(req_p95_ms=10, openrouter_rpd=1, tok_per_sec=42.5, cpu_c=55)
    assert find_forbidden_dashes("Clean API copy - OK") == []
    assert format_human_uptime(14 * 86400 + 6 * 3600) == "14d 6h"
    conn.close()
