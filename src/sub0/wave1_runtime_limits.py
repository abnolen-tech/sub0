"""Wave 1 Batch 9 Sub0 NVMe spare alert, WS counter, Qwen timeout, schema header & limits.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 506, 507, 509, 510, 512, 514.
"""

from __future__ import annotations

import asyncio
from typing import Any, Mapping

# ID 509: 25-second read timeout budget for local Qwen4 llama-server inference calls.
QWEN4_READ_TIMEOUT_SEC: float = 25.0

# ID 510: Integer API schema version header for Touch0 / /deck drift detection.
SUB0_SCHEMA_VERSION_HEADER: str = "X-Sub0-Schema-Version"
SUB0_SCHEMA_VERSION: int = 1

# ID 512: Hard row ceiling for SQLite API list/search endpoints.
MAX_SQL_RESULT_ROWS: int = 200

# ID 514: Concurrency cap for Eufy HomeBase 3 S380 snapshot fetches.
EUFY_SNAPSHOT_CONCURRENCY: int = 2


def evaluate_nvme_spare_health(spare_pct: float | int | None, *, drive_label: str = "Crucial P5 Plus", warn_below_pct: float = 90.0) -> dict[str, Any]:
    """Notify early if Crucial P5 Plus spare/life drops below 90% (ID 506)."""
    if isinstance(spare_pct, bool) or not isinstance(spare_pct, (int, float)):
        return {"drive": drive_label, "spare_pct": None, "alert": False, "status": "unknown"}
    val = float(spare_pct)
    if val < 0.0 or val > 100.0:
        return {"drive": drive_label, "spare_pct": None, "alert": False, "status": "invalid"}
    alert = val < float(warn_below_pct)
    return {
        "drive": drive_label,
        "spare_pct": round(val, 1),
        "warn_below_pct": float(warn_below_pct),
        "alert": alert,
        "priority": "P1" if alert else "Info",
        "status": "degraded" if alert else "ok",
    }


class HaWebSocketHealthCounter:
    """Tracks HA WebSocket disconnects/reconnects for /healthz observability (ID 507)."""

    def __init__(self) -> None:
        self.reconnect_count = 0
        self.disconnect_count = 0

    def record_disconnect(self) -> None:
        self.disconnect_count += 1

    def record_reconnect(self) -> None:
        self.reconnect_count += 1

    def to_healthz(self) -> dict[str, int]:
        return {
            "ha_ws_disconnect_count": self.disconnect_count,
            "ha_ws_reconnect_count": self.reconnect_count,
        }


def get_qwen4_timeout_budget(*, connect_sec: float = 3.0, read_sec: float = QWEN4_READ_TIMEOUT_SEC) -> dict[str, float]:
    """Return strict timeout budget ensuring stalled Qwen4 calls never block workers (ID 509)."""
    return {
        "connect": max(1.0, min(10.0, float(connect_sec))),
        "read": max(1.0, min(QWEN4_READ_TIMEOUT_SEC, float(read_sec))),
    }


def apply_schema_version_header(headers: Mapping[str, str] | None = None, *, version: int = SUB0_SCHEMA_VERSION) -> dict[str, str]:
    """Attach integer X-Sub0-Schema-Version header on Sub0 responses (ID 510)."""
    out = dict(headers) if headers else {}
    out[SUB0_SCHEMA_VERSION_HEADER] = str(int(version))
    return out


def clamp_sql_limit(requested_limit: int | None, *, default_limit: int = 50, max_rows: int = MAX_SQL_RESULT_ROWS) -> int:
    """Enforce explicit LIMIT <= 200 on all API list/search endpoints (ID 512)."""
    cap = max(1, int(max_rows))
    if isinstance(requested_limit, bool) or not isinstance(requested_limit, int) or requested_limit <= 0:
        return min(cap, max(1, int(default_limit)))
    return min(cap, requested_limit)


def create_eufy_snapshot_semaphore(limit: int = EUFY_SNAPSHOT_CONCURRENCY) -> asyncio.Semaphore:
    """Create asyncio.Semaphore(2) guarding HomeBase 3 S380 snapshot fetches (ID 514)."""
    return asyncio.Semaphore(max(1, min(EUFY_SNAPSHOT_CONCURRENCY, int(limit))))
