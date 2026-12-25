"""Wave 1 Batch 23 Sub0 telemetry batching, async fan-out, .env stat warning, backup sha256 & LEC alert.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret content reads.
Covers Master 1500 Wave 1 IDs: 835, 837, 838, 839, 861, 877, 895.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import pathlib
import stat
from typing import Any, Awaitable, Callable, Iterable, Mapping

# ID 835: Flush buffered 5s samples every 3 rows (15 seconds).
TELEMETRY_BATCH_SIZE: int = 3
# ID 837: Independent cadences for fast telemetry vs slow Eufy battery camera polls.
FAST_TELEMETRY_INTERVAL_SEC: int = 5
SLOW_EUFY_POLL_INTERVAL_SEC: int = 60
# ID 895: Baseline monthly LEC electric bill ($/mo) & alert multiplier (+15%).
LEC_BASELINE_MONTHLY_USD: float = 222.0
LEC_ANOMALY_MULTIPLIER: float = 1.15


class TelemetryInsertBatcher:
    """Buffer 5-second LHM samples in memory and flush every 3 rows (ID 835)."""

    def __init__(self, *, batch_size: int = TELEMETRY_BATCH_SIZE) -> None:
        self.batch_size = max(1, int(batch_size))
        self._buf: list[dict[str, Any]] = []

    def add(self, sample: Mapping[str, Any]) -> list[dict[str, Any]] | None:
        self._buf.append(dict(sample))
        if len(self._buf) >= self.batch_size:
            out = list(self._buf)
            self._buf.clear()
            return out
        return None


def poll_cadence_plan() -> dict[str, int]:
    """Separate slow 60s Eufy camera poll from 5s telemetry loop (ID 837)."""
    return {
        "telemetry_interval_sec": FAST_TELEMETRY_INTERVAL_SEC,
        "eufy_camera_interval_sec": SLOW_EUFY_POLL_INTERVAL_SEC,
    }


async def gather_poll_tasks(tasks: Iterable[Awaitable[Any]]) -> dict[str, Any]:
    """Run HAOS, LHM, and Govee polls concurrently with return_exceptions=True (ID 838)."""
    results = await asyncio.gather(*tasks, return_exceptions=True)
    ok_items: list[Any] = []
    errors: list[str] = []
    for res in results:
        if isinstance(res, BaseException):
            errors.append(type(res).__name__)
        else:
            ok_items.append(res)
    return {"results": ok_items, "errors": errors, "partial_ok": len(ok_items) > 0}


def shared_httpx_pool_policy() -> dict[str, Any]:
    """Lifespan-managed single shared AsyncClient pool bounds (ID 839)."""
    return {"single_shared_client": True, "max_connections": 20, "trust_env": False}


def check_env_file_metadata_warning(env_path: str | pathlib.Path) -> dict[str, Any]:
    """Metadata-only check (NEVER reads file contents!) warning if legacy .env exists (ID 861)."""
    p = pathlib.Path(env_path)
    if not p.exists():
        return {"exists": False, "warning": False, "message": ""}
    try:
        mode = p.stat().st_mode
        world_readable = bool(mode & stat.S_IROTH)
    except OSError:
        world_readable = False
    return {
        "exists": True,
        "world_readable": world_readable,
        "warning": True,
        "message": "Legacy .env present — migrate to Credential Manager and remove plaintext file",
    }


def write_backup_sha256_sidecar(backup_path: str | pathlib.Path) -> pathlib.Path:
    """Compute SHA-256 of SQLite backup file and write <file>.sha256 sidecar (ID 877)."""
    target = pathlib.Path(backup_path)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    sidecar = target.with_suffix(target.suffix + ".sha256")
    sidecar.write_text(f"{digest}  {target.name}\n", encoding="utf-8")
    return sidecar


def verify_backup_sha256_sidecar(backup_path: str | pathlib.Path) -> bool:
    """Verify backup file integrity against its .sha256 sidecar (ID 877)."""
    target = pathlib.Path(backup_path)
    sidecar = target.with_suffix(target.suffix + ".sha256")
    if not target.exists() or not sidecar.exists():
        return False
    expected = sidecar.read_text(encoding="utf-8").strip().split()[0].lower()
    actual = hashlib.sha256(target.read_bytes()).hexdigest().lower()
    return actual == expected


def check_lec_monthly_bill_anomaly(
    avg_7d_watts: float,
    *,
    rate_per_kwh: float = 0.145,
    baseline_usd: float = LEC_BASELINE_MONTHLY_USD,
) -> dict[str, Any]:
    """Alert if rolling 7-day watt draw projects >15% above $222/mo LEC baseline (ID 895)."""
    monthly_kwh = (max(0.0, float(avg_7d_watts)) * 24.0 * 30.0) / 1000.0
    projected_usd = round(monthly_kwh * float(rate_per_kwh), 2)
    threshold_usd = round(float(baseline_usd) * LEC_ANOMALY_MULTIPLIER, 2)
    return {
        "projected_monthly_usd": projected_usd,
        "threshold_usd": threshold_usd,
        "anomaly_alert": projected_usd > threshold_usd,
    }
