"""Wave 1 Batch 21 Sub0 dual UTC/Eastern timestamps, /overnight log filter & non-UTF8 decoding.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 797, 798, 799 (800 handled in qwen4-server-7900xtx).
"""

from __future__ import annotations

from typing import Any

from sub0.wave1_batch14_ops import format_eastern_display, normalize_utc_z_timestamp


def format_dual_overnight_timestamp(raw_ts: str) -> dict[str, str]:
    """Return both ISO-8601 UTC Z and America/New_York strings for /overnight (ID 797)."""
    utc_z = normalize_utc_z_timestamp(raw_ts)
    return {
        "utc": utc_z,
        "eastern": format_eastern_display(utc_z),
    }


def should_emit_access_log(method: str, path: str, status_code: int) -> bool:
    """Suppress noisy 200 OK GET /overnight polls while keeping errors & mutations (ID 798)."""
    m = str(method or "").upper()
    p = str(path or "").split("?", 1)[0]
    code = int(status_code)
    if m == "GET" and p == "/overnight" and code == 200:
        return False
    return True


def decode_sensor_text_safe(raw: bytes | str) -> str:
    """Decode Windows WMI/LHM sensor names safely with errors='replace' (ID 799)."""
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace").strip()
    return str(raw).strip()


def sanitize_lhm_sensor_record(raw: dict[str, Any]) -> dict[str, Any]:
    """Ensure sensor record names survive stray non-UTF8 bytes before JSON dumps (ID 799)."""
    return {
        "name": decode_sensor_text_safe(raw.get("name", "")),
        "value": raw.get("value"),
    }
