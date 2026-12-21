"""Unit tests for IDEA-042 pause lease, IDEA-045 manifest sync, IDEA-050 VRAM routing."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sub0 import agent, config


def test_pause_lease_short_circuits_reachability(tmp_path: Path, monkeypatch) -> None:
    sentinel = tmp_path / ".qwen4_paused"
    future = (datetime.now(timezone.utc) + timedelta(seconds=300)).isoformat(timespec="seconds")
    sentinel.write_text(json.dumps({"owner": "test", "expires_at_utc": future}), encoding="utf-8")

    env = {"QWEN4_REPO_ROOT": str(tmp_path), "QWEN4_API_BASE": "http://127.0.0.1:8080/v1"}
    lease = agent.read_qwen4_pause_lease(env=env)
    assert lease["paused"] is True
    assert agent.is_qwen4_reachable(env=env) is False


def test_load_qwen4_provider_manifest(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "sub0_local_provider.json").write_text(
        json.dumps(
            {
                "model": "qwen4-7900xtx",
                "base_url": "http://127.0.0.1:8080/v1",
                "active_profile": "thinking",
                "models": [{"id": "qwen4-7900xtx", "context_window": 32768, "max_output_tokens": 8192}],
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_qwen4_provider_manifest(env={"QWEN4_REPO_ROOT": str(tmp_path)})
    assert loaded is not None
    assert loaded["context_window"] == 32768
    assert loaded["active_profile"] == "thinking"


def test_should_route_to_qwen4_respects_vram_and_sensitivity() -> None:
    low_vram = {"routing_telemetry": {"vram_free_mib": 900.0, "routing_recommendation": "offload_cloud"}}
    assert agent.should_route_to_qwen4(low_vram, sensitive=False) == (False, "low_vram_headroom")
    assert agent.should_route_to_qwen4(low_vram, sensitive=True) == (True, "sensitive_local_only")

    throttle = {"routing_telemetry": {"vram_free_mib": 2200.0, "routing_recommendation": "throttle"}}
    assert agent.should_route_to_qwen4(throttle, sensitive=False) == (True, "throttle_serial")

    ok = {"routing_telemetry": {"vram_free_mib": 5000.0, "routing_recommendation": "local_ok"}}
    assert agent.should_route_to_qwen4(ok, sensitive=False) == (True, "local_ok")
