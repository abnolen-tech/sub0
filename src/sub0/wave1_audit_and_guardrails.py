"""Wave 1 Batch 8 Sub0 audit log, GPU thermal delta, Alexa Funnel metrics & RAG injection guard.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 431, 432, 433, 434, 460 (and ID 449 script test).
"""

from __future__ import annotations

import re
from collections import deque
from typing import Any, Mapping

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]+"),
    re.compile(r"(?i)((?:token|api[_-]?key|secret|password|authorization)\s*[:=]\s*['\"]?)([^\s'\",;}]+)"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b"),
)

_ALEXA_REQUIRED_KEYS: frozenset[str] = frozenset({"version", "request"})
_ALEXA_ALLOWED_KEYS: frozenset[str] = frozenset({"version", "session", "context", "request"})


def redact_audit_text(text: str) -> str:
    """Redact tokens/keys before returning entries from /audit/recent (ID 431)."""
    out = str(text)
    out = _SECRET_PATTERNS[0].sub(r"\1[REDACTED]", out)
    out = _SECRET_PATTERNS[1].sub(r"\1[REDACTED]", out)
    out = _SECRET_PATTERNS[2].sub("[REDACTED]", out)
    return out


class RecentAuditLogBuffer:
    """Bounded ring buffer serving redacted last-50 events for /audit/recent (ID 431)."""

    def __init__(self, *, max_entries: int = 50) -> None:
        self._max_entries = max(1, int(max_entries))
        self._entries: deque[dict[str, Any]] = deque(maxlen=self._max_entries)

    def append(self, *, event_type: str, summary: str, severity: str = "info", ts_iso: str = "") -> None:
        self._entries.append({
            "event_type": str(event_type).strip()[:64],
            "severity": str(severity).strip().lower()[:16],
            "summary": redact_audit_text(summary)[:512],
            "ts_iso": str(ts_iso).strip()[:40],
        })

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        cap = min(self._max_entries, max(1, int(limit)))
        items = list(self._entries)[-cap:]
        items.reverse()
        return items


def evaluate_gpu_thermal_delta(
    *,
    edge_c: float | None,
    hotspot_c: float | None,
    mem_junction_c: float | None = None,
    under_load: bool = True,
    max_delta_c: float = 28.0,
) -> dict[str, Any]:
    """Compute RX 7900 XTX hotspot-edge delta and flag paste degradation >28C under load (ID 432)."""
    if (
        edge_c is None
        or hotspot_c is None
        or isinstance(edge_c, bool)
        or isinstance(hotspot_c, bool)
    ):
        return {"delta_c": None, "mem_delta_c": None, "paste_degradation_alert": False, "status": "unknown"}
    delta = round(float(hotspot_c) - float(edge_c), 2)
    mem_delta = None
    if mem_junction_c is not None and not isinstance(mem_junction_c, bool):
        mem_delta = round(float(mem_junction_c) - float(edge_c), 2)
    alert = bool(under_load and delta > float(max_delta_c))
    return {
        "edge_c": float(edge_c),
        "hotspot_c": float(hotspot_c),
        "mem_junction_c": float(mem_junction_c) if mem_junction_c is not None and not isinstance(mem_junction_c, bool) else None,
        "delta_c": delta,
        "mem_delta_c": mem_delta,
        "paste_degradation_alert": alert,
        "priority": "P1" if alert else "Info",
        "status": "alert" if alert else "ok",
    }


class FunnelRequestMetrics:
    """Track valid vs rejected (403) requests on Tailscale Funnel :8789 (ID 433)."""

    def __init__(self, *, probe_alert_threshold: int = 10) -> None:
        self.valid_count = 0
        self.rejected_403_count = 0
        self.probe_alert_threshold = max(1, int(probe_alert_threshold))

    def record(self, status_code: int) -> None:
        if status_code == 200:
            self.valid_count += 1
        elif status_code == 403:
            self.rejected_403_count += 1

    def snapshot(self) -> dict[str, Any]:
        total = self.valid_count + self.rejected_403_count
        return {
            "port": 8789,
            "valid_count": self.valid_count,
            "rejected_403_count": self.rejected_403_count,
            "total": total,
            "reject_ratio": round(self.rejected_403_count / total, 4) if total else 0.0,
            "probing_alert": self.rejected_403_count >= self.probe_alert_threshold,
        }


def verify_alexa_funnel_request(
    *,
    user_agent: str | None,
    signature_valid: bool,
    payload: Any,
) -> dict[str, Any]:
    """Enforce Amazon UA + signature + strict JSON schema on /alexa :8789 (ID 434)."""
    ua = (user_agent or "").strip()
    ua_ok = any(token in ua for token in ("Amazon", "Alexa", "Apache-HttpClient"))
    if not ua_ok:
        return {"allowed": False, "status_code": 403, "reason": "non_amazon_user_agent"}
    if not signature_valid:
        return {"allowed": False, "status_code": 403, "reason": "invalid_signature"}
    if not isinstance(payload, dict):
        return {"allowed": False, "status_code": 403, "reason": "invalid_json_object"}
    keys = set(payload.keys())
    if not _ALEXA_REQUIRED_KEYS.issubset(keys):
        return {"allowed": False, "status_code": 403, "reason": "missing_alexa_fields"}
    if not keys.issubset(_ALEXA_ALLOWED_KEYS):
        return {"allowed": False, "status_code": 403, "reason": "unexpected_alexa_fields"}
    if not isinstance(payload.get("version"), str) or not isinstance(payload.get("request"), dict):
        return {"allowed": False, "status_code": 403, "reason": "invalid_alexa_schema_types"}
    return {"allowed": True, "status_code": 200, "reason": "verified"}


def wrap_untrusted_context(source: str, content: str) -> str:
    """Wrap RAG/HA/camera snippets in explicit untrusted delimiters (ID 460)."""
    safe_source = re.sub(r"[^a-zA-Z0-9_.:-]", "_", str(source).strip())[:48] or "unknown"
    body = str(content).replace("</untrusted_context>", "[/untrusted_context]")
    return f"<untrusted_context source=\"{safe_source}\">\n{body}\n</untrusted_context>"


def authorize_mutating_tool_call(
    *,
    tool_name: str,
    is_mutating: bool,
    has_untrusted_context: bool,
    human_confirmed: bool,
    allowlisted_tools: frozenset[str],
    args: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Require allowlist + human confirmation when untrusted context precedes mutation (ID 460)."""
    _ = args
    clean_name = tool_name.strip()
    if clean_name not in allowlisted_tools:
        return {"allowed": False, "reason": "tool_not_allowlisted", "requires_confirmation": False}
    if is_mutating and has_untrusted_context and not human_confirmed:
        return {"allowed": False, "reason": "untrusted_context_requires_human_confirmation", "requires_confirmation": True}
    return {"allowed": True, "reason": "authorized", "requires_confirmation": False}
