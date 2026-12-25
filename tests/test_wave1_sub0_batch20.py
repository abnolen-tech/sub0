"""Tests for Wave 1 Batch 20 Sub0 guards (IDs 760, 761)."""

from __future__ import annotations

import pathlib

from sub0.wave1_batch20_guards import (
    build_mypy_strict_config,
    scan_disallowed_runtime_alter_table,
)


def test_mypy_strict_config_targets_exist_760() -> None:
    cfg = build_mypy_strict_config()
    assert cfg["strict"] is True
    assert cfg["no_implicit_optional"] is True
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    for rel in cfg["targets"]:
        assert (repo_root / rel).exists(), rel


def test_no_runtime_alter_table_761() -> None:
    src_dir = pathlib.Path(__file__).resolve().parents[1] / "src" / "sub0"
    assert scan_disallowed_runtime_alter_table(src_dir) == []
