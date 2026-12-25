"""Wave 2 Batch 37: Sub0 SQLite FTS5/WAL/VACUUM, Prometheus, Govee stats & hygiene.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 2 IDs: 1124, 1125, 1133, 1250, 1326, 1327, 1328, 1329, 1330,
1334, 1338, 1340, 1343, 1347, 1350, 1385, 1408, 1409, 1410, 1411, 1422, 1442, 1443.
"""

from __future__ import annotations

import math
import pathlib
import re
import sqlite3
import time
from collections import deque
from typing import Any, Iterable

_DASH_RE = re.compile("[\u2013\u2014]")


def open_optimized_sqlite(db_path: str | pathlib.Path) -> sqlite3.Connection:
    """Open SQLite with mmap_size=67108864 (64 MB) and WAL mode (ID 1250)."""
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA mmap_size=67108864")
    return conn


def inspect_sqlite_bloat(conn: sqlite3.Connection) -> dict[str, Any]:
    """Read table sizes, page_count, and freelist_count for bloat monitoring (IDs 1124, 1385)."""
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    freelist_count = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
    row_counts = {}
    for t in tables:
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", t):
            row_counts[t] = int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
    free_ratio = (freelist_count / page_count) if page_count else 0.0
    return {
        "page_count": page_count,
        "freelist_count": freelist_count,
        "free_ratio": round(free_ratio, 4),
        "needs_vacuum": free_ratio > 0.20,
        "row_counts": row_counts,
    }


def vacuum_into_temp(conn: sqlite3.Connection, dest_path: pathlib.Path) -> pathlib.Path:
    """Safely compact SQLite DB via VACUUM INTO target file (ID 1385)."""
    if dest_path.exists():
        dest_path.unlink()
    conn.execute("VACUUM INTO ?", (str(dest_path),))
    return dest_path


def snapshot_process_resources(*, rss_mb: float, open_fds: int) -> dict[str, Any]:
    """Structured hourly RSS memory and open descriptor snapshot (ID 1125)."""
    return {"rss_mb": round(float(rss_mb), 2), "open_fds": int(open_fds)}


def init_context_fts5(conn: sqlite3.Connection) -> None:
    """Initialize FTS5 porter-tokenizer table with incremental triggers & kv WITHOUT ROWID (IDs 1133, 1350, 1408, 1410, 1422)."""
    conn.execute("CREATE TABLE IF NOT EXISTS context_docs (id INTEGER PRIMARY KEY, category TEXT, body TEXT)")
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS context_fts USING fts5("
        "category, body, content='context_docs', content_rowid='id', tokenize='porter')"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS context_docs_ai AFTER INSERT ON context_docs BEGIN "
        "INSERT INTO context_fts(rowid, category, body) VALUES (new.id, new.category, new.body); END"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS context_docs_ad AFTER DELETE ON context_docs BEGIN "
        "INSERT INTO context_fts(context_fts, rowid, category, body) VALUES('delete', old.id, old.category, old.body); END"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS kv_state (device_id TEXT PRIMARY KEY, payload TEXT, updated_at REAL) WITHOUT ROWID"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS alert_fatigue (rule_id TEXT PRIMARY KEY, fire_count INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS overnight_thermals ("
        "date_iso TEXT PRIMARY KEY, min_c REAL, avg_c REAL, max_c REAL, idle_watts REAL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS gemini_hub_runs (workflow TEXT PRIMARY KEY, last_run_utc TEXT, status TEXT)"
    )
    conn.commit()


def search_context_fts5(conn: sqlite3.Connection, query: str, *, limit: int = 10) -> tuple[list[dict[str, Any]], float]:
    """Search FTS5 context index and return results + elapsed ms (IDs 1133, 1340, 1408)."""
    t0 = time.perf_counter()
    rows = conn.execute(
        "SELECT d.id, d.category, d.body FROM context_fts f "
        "JOIN context_docs d ON d.id = f.rowid WHERE context_fts MATCH ? LIMIT ?",
        (str(query), max(1, int(limit))),
    ).fetchall()
    ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return [{"id": r[0], "category": r[1], "body": r[2]} for r in rows], ms


def index_home_manual(conn: sqlite3.Connection, manual_name: str, text: str) -> None:
    """Index home hardware manual text into context_bus FTS5 for local Qwen4 RAG (ID 1422)."""
    conn.execute("INSERT INTO context_docs (category, body) VALUES (?, ?)", (f"manual:{manual_name}", str(text)))
    conn.commit()


def summarize_govee_diagnostics(device_stats: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Summarize Govee LAN UDP response times, firmware versions & BT-only proxy RSSI (IDs 1326, 1338, 1347)."""
    devices = list(device_stats)
    bt_only = [d for d in devices if str(d.get("transport", "")).lower() == "bt"]
    return {
        "total": len(devices),
        "bt_only_count": len(bt_only),
        "firmware_map": {str(d.get("id")): str(d.get("firmware", "unknown")) for d in devices},
        "bt_proxy_rssi": {str(d.get("id")): d.get("rssi") for d in bt_only},
    }


def compute_govee_lan_cloud_ratio(*, lan_calls: int, cloud_calls: int) -> dict[str, Any]:
    """Daily percentage of Govee commands served via LAN UDP vs Cloud v2 (ID 1343)."""
    l_c, c_c = max(0, int(lan_calls)), max(0, int(cloud_calls))
    total = l_c + c_c
    return {"lan_pct": round((l_c / total) * 100.0, 2) if total else 100.0, "total": total}


def export_sub0_notebook_markdown(*, uptime_sla_pct: float, local_ai_pct: float, db_mb: float) -> str:
    """Generate weekly Markdown snapshot for NotebookLM Home Stack notebook (ID 1327)."""
    return (
        "# Sub0 Weekly Health Snapshot\n"
        f"- 30-Day Uptime SLA: {uptime_sla_pct:.2f}%\n"
        f"- Local Qwen4 Share: {local_ai_pct:.2f}%\n"
        f"- context_bus.db Size: {db_mb:.2f} MB\n"
    )


def compute_30d_uptime_sla(heartbeats_ok: int, total_minutes: int = 30 * 24 * 60) -> float:
    """Calculate 30-day rolling availability % from 1-minute heartbeats (ID 1328)."""
    denom = max(1, int(total_minutes))
    return round(min(100.0, (max(0, int(heartbeats_ok)) / denom) * 100.0), 3)


def record_alert_fatigue(conn: sqlite3.Connection, rule_id: str) -> int:
    """Increment weekly alert-fatigue counter per rule in SQLite (ID 1329)."""
    conn.execute(
        "INSERT INTO alert_fatigue (rule_id, fire_count) VALUES (?, 1) "
        "ON CONFLICT(rule_id) DO UPDATE SET fire_count = fire_count + 1",
        (str(rule_id),),
    )
    conn.commit()
    return int(conn.execute("SELECT fire_count FROM alert_fatigue WHERE rule_id = ?", (str(rule_id),)).fetchone()[0])


def record_overnight_thermal(conn: sqlite3.Connection, date_iso: str, temps_c: Iterable[float], idle_watts: float) -> dict[str, Any]:
    """Store 06:00 overnight min/avg/max thermal baseline in SQLite (ID 1330)."""
    vals = [float(t) for t in temps_c] or [0.0]
    row = (str(date_iso), round(min(vals), 1), round(sum(vals) / len(vals), 1), round(max(vals), 1), round(float(idle_watts), 1))
    conn.execute("INSERT OR REPLACE INTO overnight_thermals VALUES (?, ?, ?, ?, ?)", row)
    conn.commit()
    return {"date_iso": row[0], "min_c": row[1], "avg_c": row[2], "max_c": row[3], "idle_watts": row[4]}


def record_gemini_hub_heartbeat(conn: sqlite3.Connection, workflow: str, last_run_utc: str, status: str) -> None:
    """Record read-only last-seen heartbeat of a Gemini Automations Hub workflow (ID 1411)."""
    conn.execute("INSERT OR REPLACE INTO gemini_hub_runs VALUES (?, ?, ?)", (str(workflow), str(last_run_utc), str(status)))
    conn.commit()


class RouteLatencyRingBuffer:
    """Last-500 request latency ring buffer exposing p50/p95/p99 per route (ID 1334)."""

    def __init__(self, *, maxlen: int = 500) -> None:
        self._maxlen = max(10, int(maxlen))
        self._routes: dict[str, deque[float]] = {}

    def record(self, route: str, ms: float) -> None:
        self._routes.setdefault(str(route), deque(maxlen=self._maxlen)).append(max(0.0, float(ms)))

    def stats(self, route: str) -> dict[str, float]:
        vals = sorted(self._routes.get(str(route), ()))
        if not vals:
            return {"p50": 0.0, "p95": 0.0, "p99": 0.0}
        def _p(p: float) -> float:
            return round(vals[max(0, min(len(vals) - 1, math.ceil(p * len(vals)) - 1))], 2)
        return {"p50": _p(0.50), "p95": _p(0.95), "p99": _p(0.99)}


def format_sub0_prometheus_metrics(*, req_p95_ms: float, openrouter_rpd: int, tok_per_sec: float, cpu_c: float) -> str:
    """Lightweight Prometheus text exposition for 127.0.0.1:8788/metrics (ID 1409)."""
    return "\n".join([
        f"sub0_request_p95_ms {float(req_p95_ms):.2f}",
        f"sub0_openrouter_rpd_used {int(openrouter_rpd)}",
        f"sub0_qwen4_tok_per_sec {float(tok_per_sec):.2f}",
        f"sub0_cpu_temp_c {float(cpu_c):.1f}",
        "",
    ])


def find_forbidden_dashes(text: str) -> list[str]:
    """Check API copy for forbidden em-dashes or en-dashes (ID 1442)."""
    return _DASH_RE.findall(str(text or ""))


def format_human_uptime(uptime_seconds: float) -> str:
    """Friendly uptime string like '14d 6h' for /overnight (ID 1443)."""
    total = max(0, int(uptime_seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"{days}d {hours}h"
    return f"{hours}h {mins}m"
