"""Tests for Wave 1 Batch 18 Sub0 ops (IDs 710-717)."""

from __future__ import annotations

import json
import pathlib

from sub0.wave1_batch18_ops import (
    KioskBatteryCurveStore,
    analyze_vram_fragmentation_trend,
    build_human_http_error,
    build_redacted_config_view,
    check_windows_pending_reboot,
    evaluate_presence_freshness,
    fast_json_dumps_bytes,
    translate_status_for_dad,
)


def test_dad_status_phrasing_710() -> None:
    assert translate_status_for_dad("LHM_OK") == "All Systems Normal"
    assert translate_status_for_dad("HA_WS_CONNECTED") == "Home Hub Connected"
    assert translate_status_for_dad("UNKNOWN_CODE") == "Status Checked"


def test_redacted_config_view_711() -> None:
    view = build_redacted_config_view({
        "port": 8788,
        "ttl_sec": 30,
        "api_token": "MUST_NOT_LEAK",
        "secret_key": "NOPE",
        "adrenalin_pin": "26.11.2",
        "extra_unlisted": "skip",
    })
    assert view == {"port": 8788, "ttl_sec": 30, "adrenalin_pin": "26.11.2"}


def test_vram_fragmentation_trend_712() -> None:
    flat = analyze_vram_fragmentation_trend([
        {"used_gb": 16.0, "total_gb": 24.0},
        {"used_gb": 16.5, "total_gb": 24.0},
    ])
    assert flat["leak_alert"] is False
    leak = analyze_vram_fragmentation_trend([
        {"used_gb": 16.0, "total_gb": 24.0},
        {"used_gb": 20.0, "total_gb": 24.0},
    ])
    assert leak["leak_alert"] is True


def test_human_http_error_713() -> None:
    err = build_human_http_error(403, detail="bad token")
    assert err["error_code"] == "FORBIDDEN"
    assert err["message"]
    assert err["remediation_hint"]


def test_windows_pending_reboot_714() -> None:
    assert check_windows_pending_reboot(registry_probe_fn=lambda: True)["pending_reboot"] is True
    assert check_windows_pending_reboot(registry_probe_fn=lambda: False)["label"] == "No Reboot Pending"


def test_presence_freshness_715() -> None:
    res = evaluate_presence_freshness({"Andrew": 5.0, "Greg": 45.0, "Guest": None})
    assert res["Andrew"]["stale"] is False
    assert res["Greg"]["stale"] is True
    assert res["Guest"]["stale"] is True


def test_kiosk_battery_curve_store_716(tmp_path: pathlib.Path) -> None:
    store = KioskBatteryCurveStore(tmp_path / "kiosk.db")
    store.record("2026-12-25T01:00:00Z", 35, True)
    store.record("2026-12-25T03:00:00Z", 79, False)
    s = store.summary()
    assert s["count"] == 2
    assert s["within_30_80_band"] is True


def test_fast_json_serializer_717() -> None:
    raw = fast_json_dumps_bytes({"ok": True, "temp": 62.5})
    assert b" " not in raw
    assert json.loads(raw.decode("utf-8")) == {"ok": True, "temp": 62.5}
