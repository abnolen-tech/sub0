"""Tests for Wave 1 Batch 13 Sub0 ops (IDs 596-610)."""

from __future__ import annotations

import json
import pathlib
from types import SimpleNamespace

import pytest

from sub0.wave1_batch13_ops import (
    ALERTS_SUMMARY_MAX_BYTES,
    GOVEE_UDP_CMD_PORT,
    GOVEE_UDP_SCAN_PORT,
    SUB0_EXPECTED_ALEMBIC_HEAD,
    GoveeBridgeWatchdog,
    GoveeDiscoveryDeduper,
    HaSupervisorUpdateSuppressor,
    MonotonicTtlCache,
    OpenRouterFailureCounter,
    Sub0SingleInstanceGuard,
    build_alerts_summary_delta,
    build_govee_udp_brightness_packet,
    build_govee_udp_scan_packet,
    build_govee_udp_turn_packet,
    build_sub0_openapi_schema,
    capture_llama_crash_tail,
    check_sqlite_disk_preflight,
    configure_rotating_jsonl_logger,
    export_openapi_artifact,
    parse_govee_udp_packet,
    scan_legacy_life360_references,
    touch_heartbeat_file,
    verify_alembic_head_revision,
)


def test_sqlite_disk_preflight_596(tmp_path: pathlib.Path) -> None:
    ok_res = check_sqlite_disk_preflight(tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=600 * 1024 * 1024))
    assert ok_res["ok"] is True
    assert ok_res["alert"] is False

    low_res = check_sqlite_disk_preflight(tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=200 * 1024 * 1024))
    assert low_res["ok"] is False
    assert low_res["alert"] is True
    assert low_res["reason"] == "low_disk_space"


def test_govee_udp_packet_framing_597() -> None:
    port, raw = build_govee_udp_scan_packet()
    assert port == GOVEE_UDP_SCAN_PORT
    assert parse_govee_udp_packet(raw) == {"cmd": "scan", "data": {"account_topic": "reserve"}}

    port, raw = build_govee_udp_turn_packet(True)
    assert port == GOVEE_UDP_CMD_PORT
    assert parse_govee_udp_packet(raw) == {"cmd": "turn", "data": {"value": 1}}

    port, raw = build_govee_udp_brightness_packet(150)
    assert port == GOVEE_UDP_CMD_PORT
    assert parse_govee_udp_packet(raw)["data"]["value"] == 100

    with pytest.raises(ValueError):
        parse_govee_udp_packet(b'{"bad": 1}')


def test_openrouter_failed_call_counting_598(tmp_path: pathlib.Path) -> None:
    counter = OpenRouterFailureCounter(tmp_path / "or.db")
    for _ in range(44):
        res = counter.record_response(200, utc_day="2026-12-25")
    assert res["warn_tripped"] is False
    res45 = counter.record_response(429, utc_day="2026-12-25")
    assert res45["call_count"] == 45
    assert res45["error_count"] == 1
    assert res45["warn_tripped"] is True
    assert res45["cap_tripped"] is False
    for _ in range(4):
        counter.record_response(200, utc_day="2026-12-25")
    res50 = counter.record_response(500, utc_day="2026-12-25")
    assert res50["call_count"] == 50
    assert res50["error_count"] == 2
    assert res50["cap_tripped"] is True


def test_govee_bridge_watchdog_599() -> None:
    wd = GoveeBridgeWatchdog()
    for i in range(5):
        out = wd.record_probe(False)
        assert out["alert"] is False
        assert out["consecutive_failures"] == i + 1
    tripped = wd.record_probe(False)
    assert tripped["alert"] is True
    assert tripped["consecutive_failures"] == 6
    reset = wd.record_probe(True)
    assert reset["alert"] is False
    assert reset["consecutive_failures"] == 0


def test_heartbeat_file_600(tmp_path: pathlib.Path) -> None:
    hb = tmp_path / "sub0.heartbeat.json"
    written = touch_heartbeat_file(hb, service="sub0-8788", monotonic_sec=12.5)
    loaded = json.loads(hb.read_text(encoding="utf-8"))
    assert loaded == written
    assert loaded["service"] == "sub0-8788"
    assert loaded["monotonic_sec"] == 12.5


def test_no_legacy_life360_in_sub0_601() -> None:
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    assert scan_legacy_life360_references(repo_root) == []


def test_govee_discovery_deduper_602() -> None:
    t = [100.0]
    deduper = GoveeDiscoveryDeduper(ttl_sec=300.0, now_fn=lambda: t[0])
    assert deduper.accept("192.168.1.50", "H6199") is True
    assert deduper.accept("192.168.1.50", "h6199") is False
    assert deduper.accept("192.168.1.51", "H6199") is True
    t[0] = 401.0
    assert deduper.accept("192.168.1.50", "H6199") is True


def test_rotating_jsonl_logger_603(tmp_path: pathlib.Path) -> None:
    log_file = tmp_path / "sub0.jsonl"
    logger = configure_rotating_jsonl_logger(log_file, logger_name="test.sub0.jsonl")
    logger.info("GET /overnight?token=abc123", extra={"request_id": "req-42"})
    for h in logger.handlers:
        h.flush()
        h.close()
    line = log_file.read_text(encoding="utf-8").strip()
    obj = json.loads(line)
    assert obj["request_id"] == "req-42"
    assert "abc123" not in obj["msg"]
    assert "[REDACTED]" in obj["msg"]


def test_openapi_artifact_matches_pinned_604(tmp_path: pathlib.Path) -> None:
    repo_artifact = pathlib.Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
    expected = export_openapi_artifact(tmp_path / "openapi.json").read_text(encoding="utf-8")
    assert repo_artifact.exists()
    assert repo_artifact.read_text(encoding="utf-8") == expected
    assert build_sub0_openapi_schema()["openapi"] == "3.1.0"


def test_alerts_summary_delta_4kb_cap_605() -> None:
    alerts = [
        {"dedup_key": f"info-{i}", "severity": "info", "message": "x" * 160}
        for i in range(40)
    ]
    alerts.append({"dedup_key": "crit-1", "severity": "critical", "message": "disk low?token=secret99"})
    alerts.append({"dedup_key": "crit-1", "severity": "info", "message": "duplicate ignored"})
    delta = build_alerts_summary_delta(alerts)
    encoded = json.dumps(delta, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= ALERTS_SUMMARY_MAX_BYTES
    assert delta["alerts"][0]["dedup_key"] == "crit-1"
    assert delta["alerts"][0]["severity"] == "critical"
    assert "secret99" not in delta["alerts"][0]["message"]
    assert delta["truncated"] > 0


def test_haos_update_suppressor_606() -> None:
    t = [10.0]
    sup = HaSupervisorUpdateSuppressor(window_sec=180.0, now_fn=lambda: t[0])
    sup.mark_restarting()
    res = sup.handle_status(502)
    assert res["suppress_error_log"] is True
    assert res["pill"] == "HA Updating"
    t[0] = 200.0
    after = sup.handle_status(503)
    assert after["suppress_error_log"] is False
    assert after["pill"] == "HA Offline"


def test_monotonic_ttl_cache_607() -> None:
    t = [500.0]
    cache = MonotonicTtlCache(ttl_sec=10.0, now_fn=lambda: t[0])
    cache.set("k", {"v": 1})
    t[0] = 505.0
    assert cache.get("k") == {"v": 1}
    t[0] = 510.1
    assert cache.get("k") is None


def test_llama_crash_tail_608(tmp_path: pathlib.Path) -> None:
    lines = [f"err line {i}" for i in range(80)] + ["fail http://127.0.0.1:8080/?api_key=xyz999"]
    log_path = tmp_path / "llama_crash.log"
    rec = capture_llama_crash_tail(3221225477, lines, log_path)
    assert rec["exit_code"] == 3221225477
    assert rec["line_count"] == 50
    assert "xyz999" not in log_path.read_text(encoding="utf-8")


def test_alembic_head_lock_609() -> None:
    assert verify_alembic_head_revision(SUB0_EXPECTED_ALEMBIC_HEAD)["ok"] is True
    with pytest.raises(RuntimeError):
        verify_alembic_head_revision("old_rev_0000")


def test_single_instance_guard_610(tmp_path: pathlib.Path) -> None:
    g1 = Sub0SingleInstanceGuard("Sub0TestMutex610", lock_dir=tmp_path)
    g2 = Sub0SingleInstanceGuard("Sub0TestMutex610", lock_dir=tmp_path)
    with g1:
        assert g2.acquire() is False
    assert g2.acquire() is True
    g2.release()
