"""Unit tests for Wave 1 Batch 10 Sub0 snapshot hook, Uvicorn worker cap & Alembic batch mode."""

from __future__ import annotations

from pathlib import Path

from sub0.wave1_process_config import (
    ALEMBIC_SQLITE_BATCH_CONFIG,
    UVICORN_WINDOWS_WORKERS,
    get_alembic_sqlite_configure_kwargs,
    get_uvicorn_runtime_config,
)


def test_pre_update_snapshot_script_keys_only_id508() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "snapshot_pre_update.ps1"
    assert script.is_file()
    text = script.read_text(encoding="utf-8")
    assert "env_key_names" in text
    assert "WhatIfOnly" in text
    assert "Matches[1]" in text
    assert "Matches[2]" not in text


def test_uvicorn_windows_single_worker_id515() -> None:
    assert UVICORN_WINDOWS_WORKERS == 1
    cfg = get_uvicorn_runtime_config(is_windows=True, requested_workers=4)
    assert cfg["workers"] == 1
    assert cfg["single_process_state_safe"] is True
    linux = get_uvicorn_runtime_config(is_windows=False, requested_workers=4)
    assert linux["workers"] == 4


def test_alembic_sqlite_render_as_batch_id516() -> None:
    assert ALEMBIC_SQLITE_BATCH_CONFIG == {"render_as_batch": True}
    assert get_alembic_sqlite_configure_kwargs(database_url="sqlite:///context_bus.db")["render_as_batch"] is True
    assert get_alembic_sqlite_configure_kwargs(database_url="postgresql://host/db")["render_as_batch"] is False
