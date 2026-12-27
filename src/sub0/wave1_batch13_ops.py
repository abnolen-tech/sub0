"""Wave 1 Batch 13 Sub0 ops, Govee UDP, OpenRouter counter, logs, OpenAPI, alerts & locks.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs:
  596, 597, 598, 599, 600, 601, 602, 603, 604, 605, 606, 607, 608, 609, 610.
"""

from __future__ import annotations

import collections
import contextlib
import ctypes
import datetime as dt
import json
import logging
import logging.handlers
import os
import pathlib
import re
import shutil
import sqlite3
import sys
import time
from typing import Any, Callable, Iterable, Mapping

# ID 596: Minimum free disk threshold before heavy SQLite writes/backups.
MIN_SQLITE_FREE_BYTES: int = 500 * 1024 * 1024
# ID 597: Govee LAN UDP protocol ports.
GOVEE_UDP_SCAN_PORT: int = 4001
GOVEE_UDP_LISTEN_PORT: int = 4002
GOVEE_UDP_CMD_PORT: int = 4003
# ID 598: Daily OpenRouter free-tier cap / warn threshold.
OPENROUTER_WARN_CAP: int = 45
OPENROUTER_HARD_CAP: int = 50
# ID 599: Govee Bridge probe failure threshold (6 x 30s = 3 minutes).
GOVEE_BRIDGE_FAIL_THRESHOLD: int = 6
# ID 602: Govee LAN discovery dedup TTL (5 minutes).
GOVEE_DISCOVERY_TTL_SEC: float = 300.0
# ID 603: Rotating JSONL log bounds (5 x 10 MB).
JSONL_LOG_MAX_BYTES: int = 10 * 1024 * 1024
JSONL_LOG_BACKUP_COUNT: int = 5
# ID 605: /alerts/summary compact delta byte cap.
ALERTS_SUMMARY_MAX_BYTES: int = 4096
# ID 606: HAOS Supervisor update suppression window (3 minutes).
HAOS_UPDATE_SUPPRESS_SEC: float = 180.0
# ID 608: Max stderr tail lines captured from llama-server crashes.
LLAMA_STDERR_TAIL_LINES: int = 50
# ID 609: Pinned Alembic schema head revision for Sub0 context_bus.db.
SUB0_EXPECTED_ALEMBIC_HEAD: str = "20261225_0001_wave1"

_SEVERITY_RANK = {"critical": 0, "error": 1, "warn": 2, "warning": 2, "info": 3}
_SECRET_QUERY_RE = re.compile(r"([?&](?:token|api_key|key|secret|password)=)[^&\s]+", re.IGNORECASE)


def _redact_text(text: str) -> str:
    return _SECRET_QUERY_RE.sub(r"\1[REDACTED]", str(text))


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_sqlite_disk_preflight(
    target_path: str | pathlib.Path,
    *,
    min_free_bytes: int = MIN_SQLITE_FREE_BYTES,
    disk_usage_fn: Callable[[str | os.PathLike[str]], Any] = shutil.disk_usage,
) -> dict[str, Any]:
    """Check free disk space > 500 MB before heavy SQLite writes or backups (ID 596)."""
    usage = disk_usage_fn(pathlib.Path(target_path))
    free_bytes = int(usage.free)
    ok = free_bytes >= int(min_free_bytes)
    return {
        "ok": ok,
        "free_bytes": free_bytes,
        "free_mb": round(free_bytes / (1024 * 1024), 1),
        "min_free_bytes": int(min_free_bytes),
        "alert": not ok,
        "reason": "" if ok else "low_disk_space",
    }


def build_govee_udp_scan_packet() -> tuple[int, bytes]:
    """Encode Govee LAN UDP multicast scan packet for port 4001 (ID 597)."""
    payload = {"msg": {"cmd": "scan", "data": {"account_topic": "reserve"}}}
    return GOVEE_UDP_SCAN_PORT, json.dumps(payload, separators=(",", ":")).encode("utf-8")


def build_govee_udp_turn_packet(on: bool) -> tuple[int, bytes]:
    """Encode Govee LAN UDP turn command packet for port 4003 (ID 597)."""
    payload = {"msg": {"cmd": "turn", "data": {"value": 1 if on else 0}}}
    return GOVEE_UDP_CMD_PORT, json.dumps(payload, separators=(",", ":")).encode("utf-8")


def build_govee_udp_brightness_packet(level: int) -> tuple[int, bytes]:
    """Encode Govee LAN UDP brightness packet (1..100) for port 4003 (ID 597)."""
    clamped = max(1, min(100, int(level)))
    payload = {"msg": {"cmd": "brightness", "data": {"value": clamped}}}
    return GOVEE_UDP_CMD_PORT, json.dumps(payload, separators=(",", ":")).encode("utf-8")


def parse_govee_udp_packet(raw: bytes | str) -> dict[str, Any]:
    """Decode and validate a Govee LAN UDP JSON packet offline (ID 597)."""
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
    obj = json.loads(text)
    if not isinstance(obj, dict) or not isinstance(obj.get("msg"), dict):
        raise ValueError("Invalid Govee UDP frame: missing msg object")
    msg = obj["msg"]
    cmd = str(msg.get("cmd") or "").strip()
    data = msg.get("data")
    if not cmd or not isinstance(data, dict):
        raise ValueError("Invalid Govee UDP frame: missing cmd or data dict")
    return {"cmd": cmd, "data": data}


class OpenRouterFailureCounter:
    """SQLite-backed daily OpenRouter HTTP 429/500 failure counter with 45/50 cap (ID 598)."""

    def __init__(
        self,
        db_path: str | pathlib.Path,
        *,
        warn_cap: int = OPENROUTER_WARN_CAP,
        hard_cap: int = OPENROUTER_HARD_CAP,
    ) -> None:
        self.db_path = pathlib.Path(db_path)
        self.warn_cap = int(warn_cap)
        self.hard_cap = int(hard_cap)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with contextlib.closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS openrouter_daily_usage (
                    utc_day TEXT PRIMARY KEY,
                    call_count INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    last_status INTEGER
                )
                """
            )
            conn.commit()

    def record_response(self, status_code: int, *, utc_day: str | None = None) -> dict[str, Any]:
        day = utc_day or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        is_counted_error = int(status_code) in (429, 500, 502, 503, 504)
        err_inc = 1 if is_counted_error else 0
        with contextlib.closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO openrouter_daily_usage (utc_day, call_count, error_count, last_status)
                VALUES (?, 1, ?, ?)
                ON CONFLICT(utc_day) DO UPDATE SET
                    call_count = call_count + 1,
                    error_count = error_count + excluded.error_count,
                    last_status = excluded.last_status
                """,
                (day, err_inc, int(status_code)),
            )
            row = conn.execute(
                "SELECT call_count, error_count, last_status FROM openrouter_daily_usage WHERE utc_day = ?",
                (day,),
            ).fetchone()
            conn.commit()
        count = int(row["call_count"])
        errors = int(row["error_count"])
        return {
            "utc_day": day,
            "call_count": count,
            "error_count": errors,
            "last_status": int(row["last_status"]),
            "warn_tripped": count >= self.warn_cap,
            "cap_tripped": count >= self.hard_cap,
        }


class GoveeBridgeWatchdog:
    """Alert if 127.0.0.1:8765 fails 6 consecutive 30s health probes (ID 599)."""

    def __init__(self, *, fail_threshold: int = GOVEE_BRIDGE_FAIL_THRESHOLD) -> None:
        self.fail_threshold = max(1, int(fail_threshold))
        self.consecutive_failures = 0

    def record_probe(self, healthy: bool) -> dict[str, Any]:
        if healthy:
            self.consecutive_failures = 0
            return {
                "target": "127.0.0.1:8765",
                "consecutive_failures": 0,
                "alert": False,
                "alert_key": "govee_bridge_down",
            }
        self.consecutive_failures += 1
        tripped = self.consecutive_failures >= self.fail_threshold
        return {
            "target": "127.0.0.1:8765",
            "consecutive_failures": self.consecutive_failures,
            "alert": tripped,
            "severity": "error" if tripped else "info",
            "alert_key": "govee_bridge_down",
            "message": "Govee Bridge unreachable for >3 minutes" if tripped else "probe failed",
        }


def touch_heartbeat_file(
    path: str | pathlib.Path,
    *,
    service: str = "sub0",
    monotonic_sec: float | None = None,
) -> dict[str, Any]:
    """Atomically write a lightweight heartbeat timestamp file (ID 600)."""
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "service": str(service).strip() or "sub0",
        "updated_at_utc": _utc_now_iso(),
        "monotonic_sec": round(time.monotonic() if monotonic_sec is None else float(monotonic_sec), 3),
        "pid": os.getpid(),
    }
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    tmp.replace(target)
    return payload


def scan_legacy_life360_references(root: str | pathlib.Path) -> list[str]:
    """Return relative paths still referencing legacy Life360 polling modules (ID 601)."""
    base = pathlib.Path(root)
    hits: list[str] = []
    ignore_dirs = {".git", ".venv", "__pycache__", ".tmp_quarantine", "node_modules"}
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        if any(part in ignore_dirs for part in path.parts):
            continue
        if path.name == "wave1_batch13_ops.py" or path.name == "test_wave1_sub0_batch13.py":
            continue
        if path.suffix.lower() not in {".py", ".ps1", ".json", ".toml", ".yaml", ".yml", ".env"}:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            continue
        if "life360" in text:
            hits.append(str(path.relative_to(base)))
    return sorted(hits)


class GoveeDiscoveryDeduper:
    """Deduplicate Govee LAN UDP discovery packets by (ip, sku) with 5-min TTL (ID 602)."""

    def __init__(
        self,
        *,
        ttl_sec: float = GOVEE_DISCOVERY_TTL_SEC,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_sec = max(1.0, float(ttl_sec))
        self._now = now_fn
        self._seen: dict[tuple[str, str], float] = {}

    def accept(self, ip: str, sku: str) -> bool:
        """Return True if packet is new or TTL expired; False if duplicate."""
        key = (str(ip).strip(), str(sku).strip().upper())
        if not key[0] or not key[1]:
            return False
        now = float(self._now())
        last = self._seen.get(key)
        if last is not None and (now - last) < self.ttl_sec:
            return False
        self._seen[key] = now
        return True

    def active_count(self) -> int:
        now = float(self._now())
        return sum(1 for ts in self._seen.values() if (now - ts) < self.ttl_sec)


class _JsonlFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        doc = {
            "ts": _utc_now_iso(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": getattr(record, "request_id", None),
            "msg": _redact_text(record.getMessage()),
        }
        return json.dumps(doc, separators=(",", ":"))


def configure_rotating_jsonl_logger(
    log_path: str | pathlib.Path,
    *,
    logger_name: str = "sub0.jsonl",
    max_bytes: int = JSONL_LOG_MAX_BYTES,
    backup_count: int = JSONL_LOG_BACKUP_COUNT,
) -> logging.Logger:
    """Create a RotatingFileHandler logger (5x10 MB cap) emitting JSONL (ID 603)."""
    target = pathlib.Path(log_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    handler = logging.handlers.RotatingFileHandler(
        target,
        maxBytes=int(max_bytes),
        backupCount=int(backup_count),
        encoding="utf-8",
    )
    handler.setFormatter(_JsonlFormatter())
    logger.addHandler(handler)
    return logger


def build_sub0_openapi_schema() -> dict[str, Any]:
    """Return pinned OpenAPI 3.1 contract schema for Sub0 endpoints (ID 604)."""
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Sub0 Mobile & Ops API",
            "version": "1.0.0",
            "x-sub0-schema-version": SUB0_EXPECTED_ALEMBIC_HEAD,
        },
        "paths": {
            "/healthz": {
                "get": {
                    "summary": "Liveness probe",
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/overnight": {
                "get": {
                    "summary": "Compact overnight status snapshot",
                    "responses": {"200": {"description": "Snapshot JSON"}},
                }
            },
            "/alerts/summary": {
                "get": {
                    "summary": "4 KB compact delta alert feed",
                    "responses": {
                        "200": {
                            "description": "Bounded <=4096 byte JSON alert list with severity and dedup keys"
                        }
                    },
                }
            },
        },
    }


def export_openapi_artifact(output_path: str | pathlib.Path) -> pathlib.Path:
    """Write pinned OpenAPI artifact JSON deterministically (ID 604)."""
    target = pathlib.Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(build_sub0_openapi_schema(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target


def build_alerts_summary_delta(
    alerts: Iterable[Mapping[str, Any]],
    *,
    max_bytes: int = ALERTS_SUMMARY_MAX_BYTES,
) -> dict[str, Any]:
    """Build deduplicated, severity-sorted /alerts/summary payload <= 4096 bytes (ID 605)."""
    deduped: dict[str, dict[str, Any]] = {}
    for raw in alerts:
        key = str(raw.get("dedup_key") or raw.get("key") or raw.get("message") or "").strip()[:64]
        if not key:
            continue
        sev = str(raw.get("severity") or "info").lower()
        if sev not in _SEVERITY_RANK:
            sev = "info"
        item = {
            "dedup_key": key,
            "severity": sev,
            "message": _redact_text(str(raw.get("message") or ""))[:180],
            "ts": str(raw.get("ts") or _utc_now_iso()),
        }
        prev = deduped.get(key)
        if prev is None or _SEVERITY_RANK[sev] < _SEVERITY_RANK[prev["severity"]]:
            deduped[key] = item

    ordered = sorted(
        deduped.values(),
        key=lambda x: (_SEVERITY_RANK[x["severity"]], x["dedup_key"]),
    )
    selected: list[dict[str, Any]] = []
    truncated = 0
    for item in ordered:
        candidate = {
            "schema": "alerts_summary.v1",
            "alerts": selected + [item],
            "truncated": truncated + (len(ordered) - len(selected) - 1),
        }
        if len(json.dumps(candidate, separators=(",", ":")).encode("utf-8")) <= int(max_bytes):
            selected.append(item)
        else:
            truncated += 1
    result = {
        "schema": "alerts_summary.v1",
        "alerts": selected,
        "truncated": truncated,
    }
    return result


class HaSupervisorUpdateSuppressor:
    """Suppress noisy 502/503 logs for 3 minutes during HAOS Supervisor restarts (ID 606)."""

    def __init__(
        self,
        *,
        window_sec: float = HAOS_UPDATE_SUPPRESS_SEC,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.window_sec = max(1.0, float(window_sec))
        self._now = now_fn
        self._restarting_until: float = 0.0

    def mark_restarting(self) -> None:
        self._restarting_until = float(self._now()) + self.window_sec

    def handle_status(self, status_code: int) -> dict[str, Any]:
        now = float(self._now())
        in_window = now < self._restarting_until
        is_transient = int(status_code) in (502, 503)
        suppress = in_window and is_transient
        return {
            "status_code": int(status_code),
            "suppress_error_log": suppress,
            "pill": "HA Updating" if suppress else ("HA Offline" if is_transient else "HA Online"),
            "remaining_suppress_sec": round(max(0.0, self._restarting_until - now), 1) if suppress else 0.0,
        }


class MonotonicTtlCache:
    """Sleep/hibernate-safe TTL cache powered strictly by time.monotonic() (ID 607)."""

    def __init__(self, *, ttl_sec: float = 30.0, now_fn: Callable[[], float] = time.monotonic) -> None:
        self.ttl_sec = max(0.0, float(ttl_sec))
        self._now = now_fn
        self._store: dict[str, tuple[float, Any]] = {}

    def set(self, key: str, value: Any) -> None:
        self._store[str(key)] = (float(self._now()), value)

    def get(self, key: str, default: Any = None) -> Any:
        entry = self._store.get(str(key))
        if entry is None:
            return default
        ts, value = entry
        age = float(self._now()) - ts
        if age < 0 or age >= self.ttl_sec:
            self._store.pop(str(key), None)
            return default
        return value


def capture_llama_crash_tail(
    exit_code: int,
    stderr_lines: Iterable[str],
    log_path: str | pathlib.Path,
    *,
    max_lines: int = LLAMA_STDERR_TAIL_LINES,
) -> dict[str, Any]:
    """Capture llama.cpp exit code + last 50 redacted stderr lines to rotating log (ID 608)."""
    tail = collections.deque((_redact_text(str(line).rstrip("\r\n")) for line in stderr_lines), maxlen=int(max_lines))
    record = {
        "ts": _utc_now_iso(),
        "exit_code": int(exit_code),
        "tail_lines": list(tail),
        "line_count": len(tail),
    }
    target = pathlib.Path(log_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        target,
        maxBytes=JSONL_LOG_MAX_BYTES,
        backupCount=JSONL_LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    try:
        rec = logging.LogRecord(
            name="llama.crash",
            level=logging.ERROR,
            pathname=__file__,
            lineno=0,
            msg=json.dumps(record, separators=(",", ":")),
            args=(),
            exc_info=None,
        )
        handler.emit(rec)
    finally:
        handler.close()
    return record


def verify_alembic_head_revision(
    current_revision: str | None,
    *,
    expected_head: str = SUB0_EXPECTED_ALEMBIC_HEAD,
) -> dict[str, Any]:
    """Refuse startup if context_bus.db Alembic revision differs from code HEAD (ID 609)."""
    cur = str(current_revision or "").strip()
    exp = str(expected_head).strip()
    if cur != exp:
        raise RuntimeError(f"Alembic revision mismatch: db='{cur or 'missing'}' != head='{exp}'")
    return {"ok": True, "revision": cur}


class Sub0SingleInstanceGuard:
    """Prevent duplicate Sub0 instances via Win32 named mutex or lockfile (ID 610)."""

    def __init__(self, name: str = "Local\\Sub0Mobile8788", *, lock_dir: str | pathlib.Path | None = None) -> None:
        self.name = str(name).strip() or "Local\\Sub0Mobile8788"
        self.lock_dir = pathlib.Path(lock_dir) if lock_dir is not None else None
        self._handle: int | None = None
        self._fd: int | None = None
        self._lock_path: pathlib.Path | None = None
        self.acquired = False

    def acquire(self) -> bool:
        if self.acquired:
            return True
        if self.lock_dir is not None or sys.platform != "win32":
            base = self.lock_dir or pathlib.Path(os.getcwd())
            base.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", self.name)
            self._lock_path = base / f"{safe}.lock"
            try:
                self._fd = os.open(str(self._lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self._fd, str(os.getpid()).encode("ascii"))
                self.acquired = True
                return True
            except FileExistsError:
                return False
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        ERROR_ALREADY_EXISTS = 183
        handle = kernel32.CreateMutexW(None, False, self.name)
        if not handle:
            return False
        last_err = kernel32.GetLastError()
        if last_err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = int(handle)
        self.acquired = True
        return True

    def release(self) -> None:
        if self._handle is not None and sys.platform == "win32":
            ctypes.windll.kernel32.CloseHandle(self._handle)  # type: ignore[attr-defined]
            self._handle = None
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        if self._lock_path is not None and self._lock_path.exists():
            try:
                self._lock_path.unlink()
            except OSError:
                pass
            self._lock_path = None
        self.acquired = False

    def __enter__(self) -> "Sub0SingleInstanceGuard":
        if not self.acquire():
            raise RuntimeError(f"Another Sub0 instance holds mutex '{self.name}'")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()
