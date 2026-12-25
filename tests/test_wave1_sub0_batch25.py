"""Tests for Wave 1 Batch 25 Sub0 ops (IDs 958-962,964,966-971)."""

from __future__ import annotations

import pathlib

from sub0.wave1_batch25_ops import (
    HaRegistryCache,
    OpenRouterStatusBreakdownStore,
    bucket_sparklines_60,
    compute_overnight_etag,
    estimate_pc1_psu_delta,
    normalize_device_display_name,
    parse_llama_slots_saturation,
    should_write_telemetry_row,
    summarize_gpu_idle_vs_load,
    trim_overnight_payload,
)


def test_tasks_ps1_exists_958_961() -> None:
    script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "tasks.ps1"
    assert script.exists()
    text = script.read_text(encoding="utf-8")
    for name in ("test", "dev", "smoke"):
        assert name in text


def test_gpu_etag_psu_registry_959_960_962_964() -> None:
    assert summarize_gpu_idle_vs_load([18.0, 290.0])["idle_ok"] is True
    e1 = compute_overnight_etag({"ok": True})
    assert compute_overnight_etag({"ok": True}, if_none_match=e1["etag"])["status_code"] == 304
    assert estimate_pc1_psu_delta(140.0, 25.0, 20.0, pc1_idle=True)["idle_alert"] is True
    t = [0.0]
    cache = HaRegistryCache(ttl_sec=600.0, now_fn=lambda: t[0])
    _, c1 = cache.get(lambda: {"areas": 5})
    _, c2 = cache.get(lambda: {"areas": 6})
    assert c1 is False and c2 is True


def test_sparklines_slots_names_delta_or_trim_966_to_971(tmp_path: pathlib.Path) -> None:
    sp = bucket_sparklines_60(range(80), range(80), range(80))
    assert len(sp["gpu_temp_c"]) == 60
    sl = parse_llama_slots_saturation([{"n_past": 1200, "is_processing": True}, {"n_past": 0, "is_processing": False}])
    assert sl["active_prompt_tokens"] == 1200 and sl["busy_slots"] == 1
    assert normalize_device_display_name("camera.backyard_s340") == "Backyard SoloCam S340"
    assert should_write_telemetry_row(50.0, 50.2, 5.0) is False
    assert should_write_telemetry_row(50.0, 50.6, 5.0) is True
    assert should_write_telemetry_row(50.0, 50.0, 30.0) is True
    st = OpenRouterStatusBreakdownStore(tmp_path / "or_b25.db")
    st.record("2026-12-25", 200)
    st.record("2026-12-25", 429)
    row = st.record("2026-12-25", 503)
    assert row == {"ok_200": 1, "rl_429": 1, "err_5xx": 1}
    trimmed = trim_overnight_payload({"status": "ok", "verbose_dump": "x" * 1000})
    assert "verbose_dump" not in trimmed and trimmed["status"] == "ok"
