"""Wave 1 Batch 26 Sub0 gaming idle auto-reload & telemetry retention rollup policy.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 992, 995.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

# ID 992: Auto-reload Qwen4 10 minutes after gaming exits.
GAMING_IDLE_RELOAD_SEC: float = 10.0 * 60.0
# ID 995: Raw 5s retention (7d), 5m downsampled (7-90d), purge (>90d).
RAW_RETENTION_DAYS: int = 7
DOWNSAMPLED_RETENTION_DAYS: int = 90


def should_reload_qwen4_after_gaming(*, game_running: bool, idle_since_exit_sec: float) -> dict[str, Any]:
    """Trigger Qwen4-35B-A3B reload 10m after gaming process exits (ID 992)."""
    ready = (not game_running) and float(idle_since_exit_sec) >= GAMING_IDLE_RELOAD_SEC
    return {"reload": ready, "idle_sec": round(max(0.0, float(idle_since_exit_sec)), 1)}


def classify_telemetry_retention(age_days: float) -> str:
    """Classify sample retention tier: raw_5s (<7d), downsample_5m (7..90d), purge (>90d) (ID 995)."""
    age = float(age_days)
    if age < RAW_RETENTION_DAYS:
        return "raw_5s"
    if age <= DOWNSAMPLED_RETENTION_DAYS:
        return "downsample_5m"
    return "purge"


def rollup_bucket_min_avg_max(values: Iterable[float]) -> dict[str, float] | None:
    """Compute min/avg/max rollup stats for a 5-minute window (ID 995)."""
    vals = [float(v) for v in values]
    if not vals:
        return None
    return {
        "min": round(min(vals), 2),
        "avg": round(sum(vals) / len(vals), 2),
        "max": round(max(vals), 2),
    }
