"""Wave 1 Batch 7 Sub0 HTTP hardening, HA WebSocket router, alerts & read-only SQLite.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 366, 400, 423, 425, 426, 427, 428, 429, 430.
"""

from __future__ import annotations

import ipaddress
import json
import sqlite3
from datetime import time
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

# ID 426: 1 MiB request body ceiling.
MAX_REQUEST_BODY_BYTES: int = 1 * 1024 * 1024

# ID 427: Security response headers for Sub0 :8788 HTML/JSON responses.
SECURITY_RESPONSE_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
    ),
}

# ID 400: Default trusted host literals / suffixes for :8788 and :8789.
DEFAULT_TRUSTED_HOSTS: frozenset[str] = frozenset({
    "localhost",
    "127.0.0.1",
    "::1",
    "100.94.177.25",
})

# ID 428: Docs/schema routes restricted to loopback only.
_LOOPBACK_ONLY_DOC_PATHS: frozenset[str] = frozenset({"/docs", "/docs/", "/redoc", "/redoc/", "/openapi.json"})

# ID 425: Alert categories/severities that bypass quiet hours.
_CRITICAL_CATEGORIES: frozenset[str] = frozenset({
    "safety",
    "ups",
    "thermal",
    "door_ajar",
    "leak",
    "power",
    "pump_failure",
})
_CRITICAL_SEVERITIES: frozenset[str] = frozenset({"critical", "high", "p0", "emergency"})

# ID 430: Mirror config for Pydantic BaseModel subclasses (`model_config = ConfigDict(extra="forbid")`).
STRICT_MODEL_CONFIG: dict[str, str] = {"extra": "forbid"}


class HaWebSocketEventRouter:
    """HA WebSocket state_changed subscription builder & parser replacing 5s REST polling (ID 366)."""

    def __init__(self, *, base_backoff_sec: float = 1.0, max_backoff_sec: float = 30.0) -> None:
        self.base_backoff_sec = max(0.5, float(base_backoff_sec))
        self.max_backoff_sec = max(self.base_backoff_sec, float(max_backoff_sec))
        self._next_id = 1
        self._failures = 0

    def build_subscribe_frame(self, event_type: str = "state_changed") -> dict[str, Any]:
        msg_id = self._next_id
        self._next_id += 1
        return {"id": msg_id, "type": "subscribe_events", "event_type": event_type}

    def parse_event_frame(self, raw_json: str | bytes) -> dict[str, Any] | None:
        """Return normalized state_changed delta, or None for non-event/invalid frames."""
        try:
            payload = json.loads(raw_json)
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict) or payload.get("type") != "event":
            return None
        event = payload.get("event")
        if not isinstance(event, dict) or event.get("event_type") != "state_changed":
            return None
        data = event.get("data")
        if not isinstance(data, dict):
            return None
        entity_id = data.get("entity_id")
        if not isinstance(entity_id, str) or not entity_id.strip():
            return None
        new_state = data.get("new_state")
        return {
            "entity_id": entity_id.strip(),
            "state": new_state.get("state") if isinstance(new_state, dict) else None,
            "attributes": new_state.get("attributes", {}) if isinstance(new_state, dict) else {},
            "time_fired": event.get("time_fired"),
            "source": "ha_websocket",
        }

    def next_reconnect_delay_sec(self) -> float:
        delay = min(self.max_backoff_sec, self.base_backoff_sec * (2 ** self._failures))
        self._failures += 1
        return delay

    def mark_connected(self) -> None:
        self._failures = 0


def _is_valid_port(port_str: str) -> bool:
    if not port_str or not port_str.isascii() or not port_str.isdigit():
        return False
    port = int(port_str)
    return 1 <= port <= 65535


def _strip_host_port(raw_host: str) -> str:
    host = raw_host.strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        if end <= 1:
            return ""
        inner = host[1:end]
        rest = host[end + 1 :]
        if rest:
            if not rest.startswith(":") or not _is_valid_port(rest[1:]):
                return ""
        try:
            ipaddress.IPv6Address(inner)
        except ValueError:
            return ""
        return inner
    if "]" in host:
        return ""
    if host.count(":") == 1:
        name, port_str = host.rsplit(":", 1)
        if not name or not _is_valid_port(port_str):
            return ""
        return name
    return host


def validate_trusted_host(
    raw_host: str | None,
    *,
    allowed_hosts: frozenset[str] = DEFAULT_TRUSTED_HOSTS,
    allowed_ts_suffix: str = ".ts.net",
) -> bool:
    """Reject HTTP Host header spoofing on :8788 & :8789 (ID 400)."""
    if not isinstance(raw_host, str):
        return False
    if any(ch in raw_host for ch in ("\r", "\n", " ", "/", "@", "\\")):
        return False
    hostname = _strip_host_port(raw_host)
    if not hostname:
        return False
    if hostname in allowed_hosts:
        return True
    if allowed_ts_suffix and hostname.endswith(allowed_ts_suffix) and len(hostname) > len(allowed_ts_suffix):
        label = hostname[: -len(allowed_ts_suffix)]
        if all(ch.isalnum() or ch in ".-" for ch in label) and ".." not in label:
            return True
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_loopback or (isinstance(ip, ipaddress.IPv4Address) and ip.is_private):
            return True
    except ValueError:
        pass
    return False


class GoveeIdleWattDetector:
    """Alert if PC Smart Plug Pro stays >400W for >2h while Away (ID 423)."""

    def __init__(self, *, watt_threshold: float = 400.0, sustained_sec: float = 7200.0) -> None:
        self.watt_threshold = float(watt_threshold)
        self.sustained_sec = float(sustained_sec)
        self._high_since_ts: float | None = None

    def observe(self, *, watts: float | None, is_away: bool, now_ts: float) -> dict[str, Any]:
        if not is_away or watts is None or isinstance(watts, bool) or watts <= self.watt_threshold:
            self._high_since_ts = None
            return {"alert": False, "elapsed_sec": 0.0, "reason": "normal_or_home"}
        if self._high_since_ts is None:
            self._high_since_ts = float(now_ts)
            return {"alert": False, "elapsed_sec": 0.0, "reason": "tracking"}
        elapsed = max(0.0, float(now_ts) - self._high_since_ts)
        triggered = elapsed > self.sustained_sec
        return {
            "alert": triggered,
            "elapsed_sec": elapsed,
            "watts": float(watts),
            "priority": "P1" if triggered else "Info",
            "reason": "away_idle_watt_anomaly" if triggered else "tracking",
        }


def should_deliver_alert(
    *,
    severity: str,
    category: str,
    local_time: time,
    quiet_start: time = time(23, 0),
    quiet_end: time = time(7, 0),
) -> dict[str, Any]:
    """Suppress info/low alerts during 23:00-07:00 while passing critical/safety alerts (ID 425)."""
    sev = severity.strip().lower()
    cat = category.strip().lower()
    if sev in _CRITICAL_SEVERITIES or cat in _CRITICAL_CATEGORIES:
        return {"deliver": True, "reason": "safety_or_critical_bypass"}
    if quiet_start > quiet_end:
        in_quiet = local_time >= quiet_start or local_time < quiet_end
    else:
        in_quiet = quiet_start <= local_time < quiet_end
    if in_quiet and sev in {"info", "low", "debug"}:
        return {"deliver": False, "reason": "quiet_hours_suppressed"}
    return {"deliver": True, "reason": "allowed"}


def check_request_body_size(
    *,
    content_length_header: str | None = None,
    actual_bytes: int | None = None,
    max_bytes: int = MAX_REQUEST_BODY_BYTES,
) -> dict[str, Any]:
    """Reject JSON POST bodies exceeding 1 MB with HTTP 413 (ID 426)."""
    limit = max(1, int(max_bytes))
    if content_length_header is not None and content_length_header.strip() != "":
        try:
            declared = int(content_length_header.strip())
        except ValueError:
            return {"allowed": False, "status_code": 400, "error": "invalid_content_length"}
        if declared < 0:
            return {"allowed": False, "status_code": 400, "error": "negative_content_length"}
        if declared > limit:
            return {"allowed": False, "status_code": 413, "error": "payload_too_large", "max_bytes": limit}
    if actual_bytes is not None and actual_bytes > limit:
        return {"allowed": False, "status_code": 413, "error": "payload_too_large", "max_bytes": limit}
    return {"allowed": True, "status_code": 200, "max_bytes": limit}


def apply_security_headers(headers: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return response headers merged with strict Sub0 :8788 security headers (ID 427)."""
    merged = dict(headers) if headers else {}
    for key, value in SECURITY_RESPONSE_HEADERS.items():
        merged[key] = value
    return merged


def is_docs_route_allowed(path: str, client_ip: str | None) -> bool:
    """Allow FastAPI /docs, /redoc, /openapi.json only on loopback (ID 428)."""
    normalized_path = path.split("?", 1)[0].strip().lower()
    if normalized_path not in _LOOPBACK_ONLY_DOC_PATHS:
        return True
    if not isinstance(client_ip, str) or not client_ip.strip():
        return False
    try:
        return ipaddress.ip_address(client_ip.strip()).is_loopback
    except ValueError:
        return False


def open_sqlite_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Open SQLite DB strictly via mode=ro URI for /search routes (ID 429)."""
    resolved = Path(db_path).resolve()
    posix = resolved.as_posix()
    encoded = quote(posix, safe="/:")
    uri = f"file:{encoded}?mode=ro" if posix.startswith("/") else f"file:/{encoded}?mode=ro"
    return sqlite3.connect(uri, uri=True, check_same_thread=False)


def validate_strict_post_body(
    payload: Any,
    *,
    allowed_keys: frozenset[str],
    required_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Pure-stdlib equivalent of Pydantic extra='forbid' returning HTTP 422 on unknown keys (ID 430)."""
    if not isinstance(payload, dict):
        return {"valid": False, "status_code": 422, "error": "body_must_be_object", "extra_keys": [], "missing_keys": []}
    keys = set(payload.keys())
    extra = sorted(str(k) for k in (keys - allowed_keys))
    missing = sorted(str(k) for k in (required_keys - keys))
    if extra or missing:
        return {
            "valid": False,
            "status_code": 422,
            "error": "extra_forbidden" if extra else "missing_required",
            "extra_keys": extra,
            "missing_keys": missing,
        }
    return {"valid": True, "status_code": 200, "extra_keys": [], "missing_keys": []}
