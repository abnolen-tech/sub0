"""Tests for Wave 1 Batch 29 Sub0 Overnight Brief (ID 1143)."""

from __future__ import annotations

from sub0.wave1_batch29_brief import generate_overnight_brief


def test_overnight_brief_1143() -> None:
    brief = generate_overnight_brief(locks_secure=True, pc1_hotspot_c=68.4, lec_on_track=True)
    assert "locked and secure" in brief
    assert "68 C" in brief
    assert "on track" in brief
