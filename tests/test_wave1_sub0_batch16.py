"""Tests for Wave 1 Batch 16 Sub0 security (IDs 670, 671, 672)."""

from __future__ import annotations

import pathlib

from sub0.wave1_batch16_security import (
    HA_WEBHOOK_SIG_HEADER,
    check_ha_token_scope,
    compute_ha_webhook_signature,
    extract_webhook_header,
    verify_ha_webhook_signature,
)


def test_ha_webhook_hmac_670() -> None:
    body = b'{"event":"kiosk_charger_alert"}'
    secret = "test-hmac-key-not-real"
    sig = compute_ha_webhook_signature(body, secret)
    assert verify_ha_webhook_signature(body, sig, secret) is True
    assert verify_ha_webhook_signature(body, "sha256=deadbeef", secret) is False
    assert verify_ha_webhook_signature(b'{"event":"tampered"}', sig, secret) is False
    assert extract_webhook_header({HA_WEBHOOK_SIG_HEADER.lower(): sig}) == sig


def test_ha_token_scope_separation_671() -> None:
    assert check_ha_token_scope("readonly", "states.get")["allowed"] is True
    assert check_ha_token_scope("readonly", "govee.light.turn_on")["allowed"] is False
    assert check_ha_token_scope("govee_writer", "govee.light.turn_on")["allowed"] is True
    assert check_ha_token_scope("govee_writer", "lock.unlock")["allowed"] is False
    assert check_ha_token_scope("admin", "states.get")["allowed"] is False


def test_rotate_token_script_exists_and_safe_672() -> None:
    script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "rotate_token.ps1"
    assert script.exists()
    text = script.read_text(encoding="utf-8")
    assert "$DryRun = $true" in text
    assert "48" in text
