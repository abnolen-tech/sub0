"""Wave 1 Batch 24 Sub0 OpenRouter max_tokens cap, gzip policy & SQLite tuning PRAGMAs.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 931, 932, 933.
"""

from __future__ import annotations

import sqlite3
from typing import Any

# ID 931: Automated free-tier OpenRouter max_tokens cap.
OPENROUTER_AUTO_MAX_TOKENS: int = 512
# ID 932: FastAPI GZipMiddleware minimum payload byte threshold.
SUB0_GZIP_MIN_BYTES: int = 1024
# ID 933: SQLite 16 MB cache & MEMORY temp store.
SQLITE_CACHE_SIZE_PRAGMA: int = -16000


def cap_openrouter_request_params(requested_max_tokens: int, *, automated: bool = True) -> dict[str, Any]:
    """Enforce max_tokens <= 512 on automated free-tier OpenRouter calls (ID 931)."""
    req = max(1, int(requested_max_tokens))
    capped = min(req, OPENROUTER_AUTO_MAX_TOKENS) if automated else req
    return {"max_tokens": capped, "capped": capped < req}


def should_gzip_sub0_payload(size_bytes: int, *, min_bytes: int = SUB0_GZIP_MIN_BYTES) -> bool:
    """Return True when /overnight or /telemetry payload exceeds 1 KB (ID 932)."""
    return int(size_bytes) >= int(min_bytes)


def apply_sqlite_perf_pragmas(conn: sqlite3.Connection) -> dict[str, Any]:
    """Apply cache_size=-16000 and temp_store=MEMORY on context_bus.db (ID 933)."""
    conn.execute(f"PRAGMA cache_size = {SQLITE_CACHE_SIZE_PRAGMA}")
    conn.execute("PRAGMA temp_store = MEMORY")
    cache_size = int(conn.execute("PRAGMA cache_size").fetchone()[0])
    temp_store = int(conn.execute("PRAGMA temp_store").fetchone()[0])
    return {"cache_size": cache_size, "temp_store": temp_store}
