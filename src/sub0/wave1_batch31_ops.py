"""Wave 1 Batch 31 Sub0 static cache-control policy & anonymized JSON fixture generator.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 1331, 1332 (final Wave 1 Sub0 items).
"""

from __future__ import annotations

from typing import Any


def static_cache_control_header(*, is_hashed: bool) -> str:
    """Serve hashed CSS/JS immutably; revalidate unhashed HTML/assets via ETag (ID 1331)."""
    return "public, max-age=31536000, immutable" if is_hashed else "no-cache, must-revalidate"


def generate_anonymized_overnight_fixture(*, devices_total: int = 37) -> dict[str, Any]:
    """Generate realistic anonymized /overnight JSON fixture for UI testing (ID 1332)."""
    return {
        "schema": "overnight_fixture.v1",
        "status": "ok",
        "devices_online": int(devices_total),
        "devices_total": int(devices_total),
        "brief": "All locks secure, PC 1 thermals normal, LEC spend on track.",
        "alerts": [],
    }
