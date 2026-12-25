"""Wave 1 Batch 30 Sub0 LEC tracking, ruff spec, regex, gzip backup, /status/plain, /version & async I/O.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 1147, 1236, 1237, 1238, 1239, 1240, 1241, 1242, 1244, 1245, 1246.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import pathlib
import platform
import re
from typing import Any, Iterable, Mapping

# ID 1244: Active LEC rate & last-verified date.
LEC_RATE_USD_PER_KWH: float = 0.156
LEC_RATE_EFFECTIVE_DATE: str = "Dec 2026"
# ID 1238: Secret-redaction regexes compiled once at module import time.
_COMPILED_REDACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"([?&](?:token|api_key|key|secret|password)=)[^&\s]+", re.IGNORECASE),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE),
)
_STALE_TV_TOKENS = ("chromecast", "xbr-55x900e")


def calc_lec_cost_summary(daily_kwh: Iterable[float], *, rate_usd: float = LEC_RATE_USD_PER_KWH) -> dict[str, Any]:
    """Roll up daily & monthly LEC kWh and cost with effective date (IDs 1147, 1244)."""
    vals = [max(0.0, float(x)) for x in daily_kwh]
    total_kwh = round(sum(vals), 3)
    return {
        "total_kwh": total_kwh,
        "estimated_usd": round(total_kwh * float(rate_usd), 2),
        "rate_usd_per_kwh": float(rate_usd),
        "effective_date": LEC_RATE_EFFECTIVE_DATE,
    }


def ruff_style_policy() -> dict[str, Any]:
    """Canonical ruff format + import sorting checks for pre-commit (ID 1236)."""
    return {"format_check": True, "isort_rule": "I", "line_length": 100}


def has_legacy_non_wal_sqlite_scripts(src_dir: str | pathlib.Path) -> list[str]:
    """Confirm no standalone legacy non-WAL sqlite migration scripts exist (ID 1237)."""
    root = pathlib.Path(src_dir)
    return sorted(str(p.relative_to(root)) for p in root.rglob("*legacy*sqlite*.py"))


def redact_with_precompiled_regexes(text: str) -> str:
    """Apply precompiled secret-redaction regexes cleanly (ID 1238)."""
    out = str(text)
    for pat in _COMPILED_REDACTION_PATTERNS:
        out = pat.sub(r"\1[REDACTED]", out)
    return out


def compress_backup_gzip(src_path: str | pathlib.Path, *, level: int = 6) -> pathlib.Path:
    """Compress SQLite backup file with stdlib gzip level 6 (ID 1239)."""
    src = pathlib.Path(src_path)
    dst = src.with_suffix(src.suffix + ".gz")
    with src.open("rb") as fin, gzip.open(dst, "wb", compresslevel=int(level)) as fout:
        fout.write(fin.read())
    return dst


def verify_flash_attn_in_llama_log(log_text: str) -> bool:
    """Confirm llama-server startup log reports Flash Attention active (ID 1240)."""
    lower = str(log_text or "").lower()
    return ("flash_attn" in lower or "flash attention" in lower) and ("= 1" in lower or "enabled" in lower or "on" in lower)


def format_plain_status_line(*, healthy: bool, devices_online: int, devices_total: int, alerts: int) -> str:
    """Single-line plain-text response for /status/plain (ID 1241)."""
    state = "OK" if healthy else "DEGRADED"
    return f"{state} devices={int(devices_online)}/{int(devices_total)} alerts={int(alerts)}"


def build_sub0_version_payload(*, git_sha: str, llama_build: str, uptime_sec: float) -> dict[str, Any]:
    """Return /version JSON with git SHA, Python ver, llama build & uptime (ID 1242)."""
    return {
        "git_sha": str(git_sha).strip(),
        "python_version": platform.python_version(),
        "llama_build": str(llama_build).strip(),
        "uptime_sec": round(max(0.0, float(uptime_sec)), 1),
    }


def check_stale_tvs_removed(entity_ids: Iterable[str]) -> dict[str, Any]:
    """Verify Chromecast TV & XBR-55X900E are absent from HA entity sync (ID 1245)."""
    found = sorted(
        str(eid) for eid in entity_ids if any(tok in str(eid).lower() for tok in _STALE_TV_TOKENS)
    )
    return {"clean": len(found) == 0, "stale_entities": found}


async def write_snapshot_async(path: str | pathlib.Path, payload: Mapping[str, Any]) -> pathlib.Path:
    """Offload atomic JSON snapshot write to asyncio.to_thread (ID 1246)."""
    target = pathlib.Path(path)

    def _write() -> pathlib.Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(dict(payload), separators=(",", ":")), encoding="utf-8")
        tmp.replace(target)
        return target

    return await asyncio.to_thread(_write)
