"""Wave 1 Batch 10 Sub0 Windows Uvicorn worker cap & Alembic SQLite batch config.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 515, 516 (and ID 508 snapshot script test).
"""

from __future__ import annotations

from typing import Any

# ID 515: Single async Uvicorn worker on Windows keeps TTL caches, breakers, and SQLite locks consistent.
UVICORN_WINDOWS_WORKERS: int = 1

# ID 516: Enable batch mode globally for SQLite Alembic migrations.
ALEMBIC_SQLITE_BATCH_CONFIG: dict[str, bool] = {"render_as_batch": True}


def get_uvicorn_runtime_config(*, is_windows: bool = True, requested_workers: int = 1) -> dict[str, Any]:
    """Clamp Uvicorn worker count to 1 on Windows (ID 515)."""
    workers = UVICORN_WINDOWS_WORKERS if is_windows else max(1, int(requested_workers))
    return {"workers": workers, "loop": "asyncio", "single_process_state_safe": workers == 1}


def get_alembic_sqlite_configure_kwargs(*, database_url: str) -> dict[str, Any]:
    """Enable render_as_batch=True whenever Alembic targets SQLite (ID 516)."""
    is_sqlite = str(database_url or "").strip().lower().startswith("sqlite")
    return {"render_as_batch": bool(is_sqlite), "compare_type": True}
