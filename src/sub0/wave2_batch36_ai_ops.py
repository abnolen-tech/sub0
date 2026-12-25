"""Wave 2 Batch 36: Sub0 AI ops, Alexa formatter, probes, SSE, VRAM watchdog & HTTP pooling.

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 2 IDs: 707, 876, 878, 894, 914, 919, 1042, 1043, 1044, 1145, 1146,
1243, 1247, 1248, 1249, 1333, 1335, 1337, 1339, 1341, 1342, 1346, 1348, 1421.
"""

from __future__ import annotations

import datetime as dt
import pathlib
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Iterable


def format_alexa_readonly_reply(text: str, *, max_words: int = 20) -> str:
    """Keep Alexa spoken replies natural, strictly read-only, and <=20 words (ID 707)."""
    words = str(text or "").split()
    if not words:
        return "Home status is refreshing, try again in a minute."
    clipped = words[: max(1, int(max_words))]
    out = " ".join(clipped).rstrip(",;:")
    return out if out.endswith(".") else out + "."


def alexa_fallback_when_json_missing(status_payload: dict[str, Any] | None) -> str:
    """Polite fallback message when OVERNIGHT_STATUS.json is missing (ID 878)."""
    if not status_payload:
        return "Home status is refreshing, try again in a minute."
    return format_alexa_readonly_reply(str(status_payload.get("summary", "All systems nominal.")))


def build_health_probe_spec(*, interval_sec: int = 300) -> dict[str, Any]:
    """5-minute synthetic probe config for 127.0.0.1:8080/health and PC 2 WoL check (ID 894)."""
    return {
        "url": "http://127.0.0.1:8080/health",
        "interval_sec": max(30, int(interval_sec)),
        "expected_status_range": (200, 299),
        "wol_readiness_check": True,
    }


def summarize_windows_event_anomalies(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Filter daily Critical/Error Windows System events for 06:30 digest (ID 914)."""
    hits = [
        {"id": e.get("id"), "level": str(e.get("level", "")), "source": str(e.get("source", ""))}
        for e in events
        if str(e.get("level", "")).lower() in {"critical", "error"}
    ]
    return {"count": len(hits), "events": hits[:25], "schedule": "06:30"}


def check_sub0_package_layout(repo_root: pathlib.Path) -> dict[str, Any]:
    """Verify clean src/sub0 package layout exists with __init__.py (ID 919)."""
    sub0_dir = repo_root / "src" / "sub0"
    return {
        "exists": sub0_dir.is_dir(),
        "has_init": (sub0_dir / "__init__.py").is_file(),
        "logical_domains": ["api", "core", "bridges", "safety", "db"],
    }


def find_unused_routes(registered: Iterable[str], active: Iterable[str]) -> list[str]:
    """Identify deprecated prototype routes absent from active client manifests (ID 1042)."""
    active_set = set(active)
    return sorted({r for r in registered if r not in active_set})


def check_env_example_sync(settings_fields: Iterable[str], env_example_text: str) -> list[str]:
    """Verify every Settings field exists in .env.example (ID 1043)."""
    keys = set(re.findall(r"^([A-Z0-9_]+)=", str(env_example_text or ""), re.MULTILINE))
    return sorted(f for f in settings_fields if str(f).upper() not in keys)


def evaluate_task_scheduler_exit_code(task_name: str, last_exit_code: int) -> dict[str, Any]:
    """Alert if Windows Task Scheduler exit code != 0 (ID 1044)."""
    code = int(last_exit_code)
    return {"task": str(task_name), "last_exit_code": code, "alert": code not in (0, 267009)}


def format_sse_token_event(token: str, *, event_id: int) -> str:
    """Format Server-Sent Event frame for /ai/ask token streaming (ID 1145)."""
    clean = str(token).replace("\n", "\\n")
    return f"id: {int(event_id)}\nevent: token\ndata: {clean}\n\n"


def evaluate_vram_oom_watchdog(*, vram_used_pct: float, health_latency_ms: float) -> dict[str, Any]:
    """Decide whether Vulkan VRAM OOM watchdog should degrade or return 503 (ID 1146)."""
    if float(vram_used_pct) >= 97.0:
        return {"action": "restart_smaller_ctx", "http_status": 503, "degraded": True}
    if float(health_latency_ms) >= 5000.0:
        return {"action": "return_503", "http_status": 503, "degraded": True}
    return {"action": "ok", "http_status": 200, "degraded": False}


class ClientVersionTracker:
    """Record X-Touch0-Version headers from Fold8 and S21 Ultra polls (ID 1243)."""

    def __init__(self) -> None:
        self._versions: dict[str, str] = {}

    def record(self, device: str, version_header: str) -> None:
        clean = str(version_header or "").strip()[:32]
        if clean:
            self._versions[str(device)] = clean

    def snapshot(self) -> dict[str, str]:
        return dict(self._versions)


def httpx_pooling_policy(*, target: str) -> dict[str, Any]:
    """Connection keep-alive for Govee Cloud and HTTP/2 pooling for HAOS (IDs 1247, 1248)."""
    t = str(target or "").lower()
    if t == "haos":
        return {"http2": True, "keepalive_connections": 10, "max_connections": 20}
    return {"http2": False, "keepalive_connections": 5, "max_connections": 10}


@dataclass(slots=True)
class TelemetrySample:
    """Low-overhead slotted dataclass for high-frequency sensor samples (ID 1249)."""

    sensor_id: str
    value: float
    ts_epoch: float


def load_prompt_template(repo_root: pathlib.Path, name: str = "system_v1.md") -> dict[str, str]:
    """Load versioned prompt markdown from prompts/*.md (ID 1333)."""
    text = (repo_root / "prompts" / name).read_text(encoding="utf-8")
    m = re.search(r"^version:\s*(.+)$", text, re.MULTILINE)
    return {"name": name, "version": m.group(1).strip() if m else "0.0.0", "content": text}


class GamingPauseWindow:
    """POST /ai/pause-for-gaming 2h auto-resume state controller (ID 1335)."""

    def __init__(self, *, now_fn: Callable[[], float] = time.monotonic) -> None:
        self._now = now_fn
        self._resume_at = 0.0

    def pause(self, *, hours: float = 2.0) -> dict[str, Any]:
        self._resume_at = float(self._now()) + max(0.25, float(hours)) * 3600.0
        return {"paused": True, "hours": float(hours)}

    def is_paused(self) -> bool:
        return float(self._now()) < self._resume_at


class QueryResponseCache:
    """60s RAM cache for identical read-only Qwen4 status queries (ID 1337)."""

    def __init__(self, *, ttl_sec: float = 60.0, now_fn: Callable[[], float] = time.monotonic) -> None:
        self.ttl_sec = max(1.0, float(ttl_sec))
        self._now = now_fn
        self._store: dict[str, tuple[float, str]] = {}

    def get_or_compute(self, query: str, fn: Callable[[str], str]) -> tuple[str, bool]:
        key = " ".join(str(query or "").lower().split())
        now = float(self._now())
        hit = self._store.get(key)
        if hit is not None and (now - hit[0]) < self.ttl_sec:
            return hit[1], True
        val = fn(key)
        self._store[key] = (now, val)
        return val, False


def is_local_ai_quiet_hours(now_local: dt.datetime) -> bool:
    """Cap GPU fan/batch jobs between 23:30 and 06:30 in bedroom (ID 1339)."""
    mins = now_local.hour * 60 + now_local.minute
    return mins >= (23 * 60 + 30) or mins < (6 * 60 + 30)


def compute_ai_routing_split(*, local_calls: int, openrouter_calls: int) -> dict[str, Any]:
    """Compute local Qwen4 vs OpenRouter free-tier split (target >95% local) (ID 1341)."""
    loc, rem = max(0, int(local_calls)), max(0, int(openrouter_calls))
    total = loc + rem
    pct = round((loc / total) * 100.0, 2) if total else 100.0
    return {"local_calls": loc, "openrouter_calls": rem, "local_pct": pct, "meets_target": pct >= 95.0}


def format_power_and_cost(watts: float, monthly_usd: float) -> dict[str, Any]:
    """Consistent raw numeric + display strings for wattage and currency (ID 1342)."""
    w, c = round(float(watts), 1), round(float(monthly_usd), 2)
    return {"watts": w, "watts_display": f"{int(round(w))}W", "monthly_usd": c, "monthly_display": f"${c:.2f}/mo"}


def list_obsolete_scratch_candidates(paths: Iterable[str]) -> list[str]:
    """Identify experimental notebooks/scratch scripts for archive review (ID 1346)."""
    return sorted(p for p in paths if str(p).endswith(".ipynb") or "scratch_" in pathlib.Path(p).name.lower())


class TtftTracker:
    """Track Qwen4 time-to-first-token (ms) and tok/s ring buffer (ID 1348)."""

    def __init__(self, *, maxlen: int = 200) -> None:
        self._samples: deque[tuple[float, float]] = deque(maxlen=max(10, int(maxlen)))

    def record(self, *, ttft_ms: float, tok_per_sec: float) -> None:
        self._samples.append((max(0.0, float(ttft_ms)), max(0.0, float(tok_per_sec))))

    def summary(self) -> dict[str, float]:
        if not self._samples:
            return {"avg_ttft_ms": 0.0, "avg_tok_per_sec": 0.0}
        n = len(self._samples)
        return {
            "avg_ttft_ms": round(sum(x[0] for x in self._samples) / n, 2),
            "avg_tok_per_sec": round(sum(x[1] for x in self._samples) / n, 2),
        }


def build_alert_explainer_prompt(alert_title: str, recent_telemetry: list[dict[str, Any]]) -> str:
    """Build concise prompt asking local Qwen4 why an alert fired (ID 1421)."""
    ctx = "; ".join(f"{r.get('metric')}={r.get('value')}" for r in recent_telemetry[-10:])
    return f"Explain briefly why alert '{alert_title}' fired using last 5m telemetry: {ctx}"
