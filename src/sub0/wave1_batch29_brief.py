"""Wave 1 Batch 29 Sub0 plain-English 3-sentence Overnight Brief generator (ID 1143).

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
"""

from __future__ import annotations


def generate_overnight_brief(*, locks_secure: bool, pc1_hotspot_c: float, lec_on_track: bool) -> str:
    """Return a concise 3-sentence plain-English morning household summary (ID 1143)."""
    s1 = "All doors are locked and secure." if locks_secure else "Check door lock status in read-only view."
    s2 = (
        f"PC 1 thermals stayed normal (GPU hotspot {float(pc1_hotspot_c):.0f} C)."
        if float(pc1_hotspot_c) < 88.0
        else f"PC 1 GPU hotspot ran warm overnight ({float(pc1_hotspot_c):.0f} C)."
    )
    s3 = "LEC electricity spend is on track." if lec_on_track else "LEC electricity spend is trending above baseline."
    return f"{s1} {s2} {s3}"
