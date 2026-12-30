"""Offline unit tests for Wave 9 Touch0 Sideload APK Split & Budget Policy."""

from __future__ import annotations

from pathlib import Path

from sub0.apk_split_policy import (
    APK_HARD_CAP_BYTES,
    APK_SPLIT_TRIGGER_BYTES,
    SPLIT_GRADLE_COMMAND,
    UNIFIED_GRADLE_COMMAND,
    evaluate_apk_file,
    evaluate_apk_split_policy,
)


def test_unified_apk_below_5_3_mb() -> None:
    dec = evaluate_apk_split_policy(4_902_588)
    assert dec.hard_cap_ok is True
    assert dec.split_required is False
    assert dec.mode == "unified_ok"
    assert dec.recommended_command == UNIFIED_GRADLE_COMMAND
    assert dec.headroom_to_split_kb > 600.0


def test_apk_at_or_above_5_3_mb_triggers_split() -> None:
    dec = evaluate_apk_split_policy(APK_SPLIT_TRIGGER_BYTES)
    assert dec.hard_cap_ok is True
    assert dec.split_required is True
    assert dec.mode == "split_recommended"
    assert dec.recommended_command == SPLIT_GRADLE_COMMAND


def test_apk_above_5_5_mb_fails_hard_cap_and_requires_split() -> None:
    dec = evaluate_apk_split_policy(APK_HARD_CAP_BYTES + 1024)
    assert dec.hard_cap_ok is False
    assert dec.split_required is True
    assert dec.mode == "over_hard_cap_split_mandatory"
    assert dec.recommended_command == SPLIT_GRADLE_COMMAND


def test_evaluate_apk_file_missing_and_present(tmp_path: Path) -> None:
    missing = evaluate_apk_file(tmp_path / "touch0.apk")
    assert missing["exists"] is False
    assert missing["mode"] == "missing_apk"

    fake_apk = tmp_path / "touch0.apk"
    fake_apk.write_bytes(b"0" * 1024)
    present = evaluate_apk_file(fake_apk)
    assert present["exists"] is True
    assert present["hard_cap_ok"] is True
    assert present["split_required"] is False
