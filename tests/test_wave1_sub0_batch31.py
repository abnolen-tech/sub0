"""Tests for Wave 1 Batch 31 Sub0 final Wave 1 ops (IDs 1331, 1332)."""

from __future__ import annotations

from sub0.wave1_batch31_ops import (
    generate_anonymized_overnight_fixture,
    static_cache_control_header,
)


def test_batch31_sub0_final_wave1_1331_1332() -> None:
    assert "immutable" in static_cache_control_header(is_hashed=True)
    assert "must-revalidate" in static_cache_control_header(is_hashed=False)
    fix = generate_anonymized_overnight_fixture(devices_total=37)
    assert fix["devices_online"] == 37 and fix["devices_total"] == 37 and fix["alerts"] == []
