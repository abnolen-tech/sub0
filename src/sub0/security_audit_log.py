"""SQLite WAL audit logger for blocked HTTP 401/403/409 events (Wave 0 ID: 0117)."""

from __future__ import annotations

import contextlib
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

TRACKED_BLOCKED_CODES: frozenset[int] = frozenset({401, 403, 409})
_SECRET_RE = re.compile(
    r"(Bearer\s+\S+|\bsk-[0-9A-Za-z_-]{8,}|\bAIza[0-9A-Za-z_-]{12,}|\bgsk_[0-9A-Za-z_-]{12,})",
    re.IGNORECASE,
)


def _redact(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", str(text or ""))[:240]


class SecurityAuditLog:
    """Append-only SQLite audit log recording blocked 401/403/409 requests."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS blocked_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_epoch REAL NOT NULL,
                    status_code INTEGER NOT NULL,
                    route TEXT NOT NULL,
                    client_hint TEXT NOT NULL,
                    reason TEXT NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def record_blocked(
        self,
        *,
        status_code: int,
        route: str,
        client_hint: str = "unknown",
        reason: str = "",
        ts_epoch: float | None = None,
    ) -> bool:
        code = int(status_code)
        if code not in TRACKED_BLOCKED_CODES:
            return False
        now = time.time() if ts_epoch is None else float(ts_epoch)
        with contextlib.closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO blocked_events (ts_epoch, status_code, route, client_hint, reason) VALUES (?, ?, ?, ?, ?)",
                (now, code, _redact(route), _redact(client_hint), _redact(reason)),
            )
        return True

    def list_recent(self, *, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 500))
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, ts_epoch, status_code, route, client_hint, reason FROM blocked_events ORDER BY id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [
            {
                "id": r[0],
                "ts_epoch": r[1],
                "status_code": r[2],
                "route": r[3],
                "client_hint": r[4],
                "reason": r[5],
            }
            for r in rows
        ]
