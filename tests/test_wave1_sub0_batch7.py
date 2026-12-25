"""Unit tests for Wave 1 Batch 7 Sub0 HTTP hardening, WS router, alerts & RO SQLite."""

from __future__ import annotations

import json
import sqlite3
from datetime import time
from pathlib import Path

import pytest

from sub0.wave1_http_hardening import (
    MAX_REQUEST_BODY_BYTES,
    SECURITY_RESPONSE_HEADERS,
    STRICT_MODEL_CONFIG,
    GoveeIdleWattDetector,
    HaWebSocketEventRouter,
    apply_security_headers,
    check_request_body_size,
    is_docs_route_allowed,
    open_sqlite_readonly,
    should_deliver_alert,
    validate_strict_post_body,
    validate_trusted_host,
)


def test_ha_websocket_event_router_id366() -> None:
    router = HaWebSocketEventRouter()
    sub = router.build_subscribe_frame()
    assert sub == {"id": 1, "type": "subscribe_events", "event_type": "state_changed"}
    frame = json.dumps({
        "type": "event",
        "event": {
            "event_type": "state_changed",
            "time_fired": "2026-12-25T10:00:00Z",
            "data": {"entity_id": "sensor.ups_load", "new_state": {"state": "312", "attributes": {"unit": "W"}}},
        },
    })
    parsed = router.parse_event_frame(frame)
    assert parsed is not None
    assert parsed["entity_id"] == "sensor.ups_load"
    assert parsed["state"] == "312"
    assert router.parse_event_frame("not-json") is None
    assert router.next_reconnect_delay_sec() == 1.0
    assert router.next_reconnect_delay_sec() == 2.0
    router.mark_connected()
    assert router.next_reconnect_delay_sec() == 1.0


def test_validate_trusted_host_id400() -> None:
    assert validate_trusted_host("localhost:8788") is True
    assert validate_trusted_host("127.0.0.1:8788") is True
    assert validate_trusted_host("[::1]:8788") is True
    assert validate_trusted_host("100.94.177.25:8788") is True
    assert validate_trusted_host("192.168.1.50:8788") is True
    assert validate_trusted_host("pc1.tailnet-abc.ts.net:8789") is True
    assert validate_trusted_host("evil.example.com") is False
    assert validate_trusted_host("localhost:8788@evil.com") is False
    assert validate_trusted_host("127.0.0.1\r\nX-Injected: 1") is False


def test_govee_idle_watt_detector_id423() -> None:
    det = GoveeIdleWattDetector()
    assert det.observe(watts=450, is_away=True, now_ts=0)["alert"] is False
    assert det.observe(watts=450, is_away=True, now_ts=7200)["alert"] is False
    assert det.observe(watts=450, is_away=True, now_ts=7201)["alert"] is True
    # Returning home resets timer
    assert det.observe(watts=450, is_away=False, now_ts=7250)["alert"] is False
    assert det.observe(watts=450, is_away=True, now_ts=7300)["elapsed_sec"] == 0.0


def test_pip_audit_workflow_exists_id424() -> None:
    wf = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "pip-audit.yml"
    assert wf.is_file()
    text = wf.read_text(encoding="utf-8")
    assert "pip-audit" in text
    assert 'cron: "0 6 * * 1"' in text
    assert "uv.lock" in text


def test_quiet_hours_filter_id425() -> None:
    assert should_deliver_alert(severity="info", category="routine", local_time=time(23, 30))["deliver"] is False
    assert should_deliver_alert(severity="low", category="routine", local_time=time(6, 59))["deliver"] is False
    assert should_deliver_alert(severity="info", category="routine", local_time=time(12, 0))["deliver"] is True
    assert should_deliver_alert(severity="info", category="ups", local_time=time(2, 0))["deliver"] is True
    assert should_deliver_alert(severity="critical", category="routine", local_time=time(3, 0))["deliver"] is True


def test_body_size_limit_and_security_headers_id426_id427() -> None:
    assert check_request_body_size(content_length_header=str(MAX_REQUEST_BODY_BYTES))["allowed"] is True
    assert check_request_body_size(content_length_header=str(MAX_REQUEST_BODY_BYTES + 1))["status_code"] == 413
    assert check_request_body_size(actual_bytes=MAX_REQUEST_BODY_BYTES + 10)["status_code"] == 413
    assert check_request_body_size(content_length_header="abc")["status_code"] == 400
    headers = apply_security_headers({"Content-Type": "application/json"})
    for key, val in SECURITY_RESPONSE_HEADERS.items():
        assert headers[key] == val


def test_docs_loopback_only_id428() -> None:
    assert is_docs_route_allowed("/docs", "127.0.0.1") is True
    assert is_docs_route_allowed("/redoc", "::1") is True
    assert is_docs_route_allowed("/docs", "100.94.177.25") is False
    assert is_docs_route_allowed("/openapi.json", "192.168.1.4") is False
    assert is_docs_route_allowed("/healthz", "100.94.177.25") is True


def test_open_sqlite_readonly_id429(tmp_path: Path) -> None:
    db = tmp_path / "context_bus.db"
    rw = sqlite3.connect(db)
    rw.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT);")
    rw.execute("INSERT INTO notes (body) VALUES ('hello');")
    rw.commit()
    rw.close()

    ro = open_sqlite_readonly(db)
    try:
        assert ro.execute("SELECT body FROM notes;").fetchone()[0] == "hello"
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("INSERT INTO notes (body) VALUES ('blocked');")
    finally:
        ro.close()


def test_validate_strict_post_body_id430() -> None:
    assert STRICT_MODEL_CONFIG == {"extra": "forbid"}
    ok = validate_strict_post_body({"plug": "pc", "on": False}, allowed_keys=frozenset({"plug", "on"}), required_keys=frozenset({"plug"}))
    assert ok["valid"] is True
    bad = validate_strict_post_body({"plug": "pc", "shell": "rm"}, allowed_keys=frozenset({"plug", "on"}), required_keys=frozenset({"plug"}))
    assert bad["valid"] is False
    assert bad["status_code"] == 422
    assert bad["extra_keys"] == ["shell"]
