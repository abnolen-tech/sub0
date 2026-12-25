"""Wave 1 Batch 27 Sub0 asyncio loop config, snapshot ACL metadata & 24h GPU peaks.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 996, 1022, 1046.
"""

from __future__ import annotations

import pathlib
import stat
from typing import Any, Iterable, Mapping


def telemetry_loop_plan() -> dict[str, Any]:
    """Single-process asyncio event loop config replacing 5s subprocess spawns (ID 996)."""
    return {
        "single_event_loop": True,
        "spawns_subprocesses": False,
        "sources": ["lhm", "haos", "govee"],
        "interval_sec": 5,
    }


def check_overnight_status_permissions(status_path: str | pathlib.Path) -> dict[str, Any]:
    """Metadata-only check verifying OVERNIGHT_STATUS.json is not world-writable (ID 1022)."""
    p = pathlib.Path(status_path)
    if not p.exists():
        return {"exists": False, "ok": True, "world_writable": False}
    mode = p.stat().st_mode
    world_writable = bool(mode & stat.S_IWOTH)
    return {"exists": True, "ok": not world_writable, "world_writable": world_writable}


def summarize_24h_gpu_peaks(samples: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    """Compute 24h peak GPU VRAM GB and hotspot C for /overnight (ID 1046)."""
    vram = [float(s["vram_used_gb"]) for s in samples if isinstance(s.get("vram_used_gb"), (int, float))]
    hotspot = [float(s["hotspot_c"]) for s in samples if isinstance(s.get("hotspot_c"), (int, float))]
    return {
        "peak_vram_gb_24h": round(max(vram), 2) if vram else 0.0,
        "peak_hotspot_c_24h": round(max(hotspot), 1) if hotspot else 0.0,
    }
