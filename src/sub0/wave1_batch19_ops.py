"""Wave 1 Batch 19 Sub0 LHM parser, in-memory SQLite fake, Govee 429 fallback, pyproject & Tailscale.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 739, 740, 741, 742, 743.
"""

from __future__ import annotations

import pathlib
import sqlite3
import time
import tomllib
from typing import Any, Callable, Iterable, Mapping


def find_lhm_sensor_value(
    nodes: Iterable[Mapping[str, Any]],
    *,
    hardware_type: str,
    sensor_type: str,
    sensor_name: str,
) -> float | None:
    """Resolve LibreHardwareMonitor reading by stable HardwareType+SensorType+Name (ID 739)."""
    ht = hardware_type.strip().lower()
    st = sensor_type.strip().lower()
    sn = sensor_name.strip().lower()
    for node in nodes:
        if (
            str(node.get("HardwareType") or "").strip().lower() == ht
            and str(node.get("SensorType") or "").strip().lower() == st
            and str(node.get("Name") or "").strip().lower() == sn
        ):
            val = node.get("Value")
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return float(val)
    return None


def create_in_memory_context_bus() -> sqlite3.Connection:
    """Create fast isolated in-memory SQLite context_bus fake for pytest (ID 740)."""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX idx_events_source_ts ON events (source, created_at DESC)")
    conn.commit()
    return conn


def select_govee_poll_source(*, cloud_http_status: int, lan_available: bool) -> dict[str, Any]:
    """Queue non-urgent Cloud API v2 polls on 429 and prefer LAN UDP discovery (ID 741)."""
    is_429 = int(cloud_http_status) == 429
    if lan_available:
        return {"source": "lan_udp", "queue_cloud_poll": is_429, "stalled": False}
    if is_429:
        return {"source": "cached_backoff", "queue_cloud_poll": True, "stalled": False}
    return {"source": "cloud_v2", "queue_cloud_poll": False, "stalled": False}


def verify_pyproject_uv_readiness(pyproject_path: str | pathlib.Path) -> dict[str, Any]:
    """Audit pyproject.toml structure for uv reproducibility (ID 742)."""
    data = tomllib.loads(pathlib.Path(pyproject_path).read_text(encoding="utf-8"))
    proj = data.get("project", {})
    req_py = str(proj.get("requires-python") or "")
    deps = list(proj.get("dependencies") or [])
    ok = bool(proj.get("name")) and bool(req_py) and len(deps) > 0
    return {"ok": ok, "name": proj.get("name"), "requires_python": req_py, "dep_count": len(deps)}


class TailscaleStatusMonitor:
    """Parse and cache `tailscale status --json` output for 60s (ID 743)."""

    def __init__(
        self,
        *,
        ttl_sec: float = 60.0,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_sec = max(1.0, float(ttl_sec))
        self._now = now_fn
        self._cached: dict[str, Any] | None = None
        self._stored_at: float = 0.0

    def parse_status(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        backend = str(payload.get("BackendState") or "Unknown")
        peers = payload.get("Peer") or {}
        direct_count = 0
        relay_count = 0
        for peer in peers.values():
            if not isinstance(peer, Mapping):
                continue
            if peer.get("CurAddr"):
                direct_count += 1
            elif peer.get("Relay"):
                relay_count += 1
        return {
            "backend_state": backend,
            "online": backend == "Running",
            "direct_peers": direct_count,
            "derp_relay_peers": relay_count,
        }

    def get_cached(self, fetcher: Callable[[], Mapping[str, Any]]) -> tuple[dict[str, Any], bool]:
        now = float(self._now())
        if self._cached is not None and (now - self._stored_at) < self.ttl_sec:
            return dict(self._cached), True
        parsed = self.parse_status(fetcher())
        self._cached = parsed
        self._stored_at = now
        return dict(parsed), False
