"""Tests for Wave 1 Batch 19 Sub0 ops (IDs 739-743)."""

from __future__ import annotations

import pathlib

from sub0.wave1_batch19_ops import (
    TailscaleStatusMonitor,
    create_in_memory_context_bus,
    find_lhm_sensor_value,
    select_govee_poll_source,
    verify_pyproject_uv_readiness,
)


def test_lhm_stable_sensor_matcher_739() -> None:
    nodes = [
        {"HardwareType": "GpuAmd", "SensorType": "Temperature", "Name": "GPU Hot Spot", "Value": 74.5},
        {"HardwareType": "Cpu", "SensorType": "Temperature", "Name": "Core (Tctl/Tdie)", "Value": 61.2},
    ]
    assert find_lhm_sensor_value(nodes, hardware_type="GpuAmd", sensor_type="Temperature", sensor_name="GPU Hot Spot") == 74.5
    assert find_lhm_sensor_value(nodes, hardware_type="GpuAmd", sensor_type="Power", sensor_name="Missing") is None


def test_in_memory_context_bus_740() -> None:
    conn = create_in_memory_context_bus()
    conn.execute("INSERT INTO events (source, payload, created_at) VALUES (?, ?, ?)", ("ha", "{}", "2026-12-25T10:00:00Z"))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    conn.close()


def test_govee_429_fallback_741() -> None:
    lan = select_govee_poll_source(cloud_http_status=429, lan_available=True)
    assert lan["source"] == "lan_udp"
    assert lan["queue_cloud_poll"] is True
    assert lan["stalled"] is False
    cached = select_govee_poll_source(cloud_http_status=429, lan_available=False)
    assert cached["source"] == "cached_backoff"


def test_pyproject_uv_readiness_742() -> None:
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    res = verify_pyproject_uv_readiness(repo_root / "pyproject.toml")
    assert res["ok"] is True
    assert res["name"] == "sub0"


def test_tailscale_status_monitor_743() -> None:
    t = [100.0]
    calls = [0]

    def fetch() -> dict:
        calls[0] += 1
        return {
            "BackendState": "Running",
            "Peer": {
                "p1": {"CurAddr": "192.168.1.5:41641", "Relay": ""},
                "p2": {"CurAddr": "", "Relay": "atl"},
            },
        }

    mon = TailscaleStatusMonitor(ttl_sec=60.0, now_fn=lambda: t[0])
    s1, cached1 = mon.get_cached(fetch)
    assert cached1 is False
    assert s1["online"] is True
    assert s1["direct_peers"] == 1
    assert s1["derp_relay_peers"] == 1
    _, cached2 = mon.get_cached(fetch)
    assert cached2 is True
    assert calls[0] == 1
