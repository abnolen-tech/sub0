"""Local JSONL run telemetry and usage summary for Sub0."""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_TELEMETRY_PATH = Path(".sub0") / "runs.jsonl"
LOCAL_PROVIDERS: frozenset[str] = frozenset({"local-qwen4", "ollama"})


@dataclass(frozen=True)
class RunRecord:
    """Sanitized, secret-free telemetry record for a single Sub0 run."""

    timestamp: str
    provider: str
    model: str
    mode: str
    task: str
    status: str
    zero_cost_verified: bool = True
    latency_ms: int | None = None
    workers_used: tuple[str, ...] = ()
    fallback_reason: str | None = None
    estimated_input_chars: int = 0
    estimated_output_chars: int = 0

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "timestamp": self.timestamp,
            "provider": self.provider,
            "model": self.model,
            "mode": self.mode,
            "task": self.task,
            "status": self.status,
            "zero_cost_verified": self.zero_cost_verified,
        }
        if self.latency_ms is not None:
            payload["latency_ms"] = self.latency_ms
        if self.workers_used:
            payload["workers_used"] = list(self.workers_used)
        if self.fallback_reason:
            payload["fallback_reason"] = self.fallback_reason
        if self.estimated_input_chars > 0:
            payload["estimated_input_chars"] = self.estimated_input_chars
        if self.estimated_output_chars > 0:
            payload["estimated_output_chars"] = self.estimated_output_chars
        return payload


def infer_provider(model: str) -> str:
    """Infer the provider name from a validated $0.00 model slug."""
    clean = (model or "").strip()
    lower = clean.lower()
    if lower.startswith("groq/"):
        return "groq"
    if lower.startswith("openrouter/"):
        return "openrouter"
    if lower.startswith(("ollama/", "ollama_chat/")):
        return "ollama"
    if lower == "openai/qwen4-7900xtx" or "qwen4" in lower:
        return "local-qwen4"
    return "google-ai-studio"


def record_run(
    *,
    model: str,
    mode: str,
    task: str,
    status: str,
    zero_cost_verified: bool = True,
    provider: str | None = None,
    telemetry_path: Path | None = None,
    latency_ms: int | None = None,
    workers_used: tuple[str, ...] | list[str] = (),
    fallback_reason: str | None = None,
    estimated_input_chars: int = 0,
    estimated_output_chars: int = 0,
) -> RunRecord:
    """Append a single secret-free JSONL telemetry entry to .sub0/runs.jsonl."""
    path = telemetry_path or DEFAULT_TELEMETRY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    entry = RunRecord(
        timestamp=datetime.now(timezone.utc).isoformat(),
        provider=provider or infer_provider(model),
        model=model,
        mode=mode,
        task=task,
        status=status,
        zero_cost_verified=zero_cost_verified,
        latency_ms=latency_ms,
        workers_used=tuple(workers_used),
        fallback_reason=fallback_reason,
        estimated_input_chars=max(0, estimated_input_chars),
        estimated_output_chars=max(0, estimated_output_chars),
    )
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry.to_dict()) + "\n")
    return entry


def load_recent_cloud_timestamps(
    telemetry_path: Path | None = None,
    *,
    now: float | None = None,
    window_seconds: float = 86400.0,
) -> list[float]:
    """Return epoch seconds for recent live cloud runs to hydrate persistent rate caps."""
    current = time.time() if now is None else now
    cutoff = current - window_seconds
    timestamps: list[float] = []
    for record in load_runs(telemetry_path):
        if record.get("mode") != "live":
            continue
        if record.get("status") == "rate_limited":
            continue
        model_name = str(record.get("model", ""))
        provider = str(record.get("provider") or infer_provider(model_name))
        if provider in LOCAL_PROVIDERS or infer_provider(model_name) in LOCAL_PROVIDERS:
            continue
        raw_ts = record.get("timestamp")
        if not isinstance(raw_ts, str) or not raw_ts:
            continue
        try:
            parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        epoch = parsed.timestamp()
        if cutoff < epoch <= current:
            timestamps.append(epoch)
    timestamps.sort()
    return timestamps


def load_runs(telemetry_path: Path | None = None) -> list[dict[str, Any]]:
    """Load JSONL run records from .sub0/runs.jsonl, ignoring blank/corrupt lines."""
    path = telemetry_path or DEFAULT_TELEMETRY_PATH
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def format_stats_table(telemetry_path: Path | None = None) -> str:
    """Return a formatted usage summary table from .sub0/runs.jsonl."""
    records = load_runs(telemetry_path)
    total_runs = len(records)
    if total_runs == 0:
        return (
            "Sub0 Usage Summary\n"
            "------------------\n"
            "Total runs          : 0\n"
            "Zero-cost verified  : 0 / 0\n"
            "No runs recorded yet in .sub0/runs.jsonl."
        )

    zero_cost_count = sum(1 for r in records if r.get("zero_cost_verified") is True)
    by_model: Counter[str] = Counter(str(r.get("model", "unknown")) for r in records)
    by_provider: Counter[str] = Counter(
        str(r.get("provider") or infer_provider(str(r.get("model", "")))) for r in records
    )
    by_status: Counter[str] = Counter(str(r.get("status", "unknown")) for r in records)
    fallback_count = sum(1 for r in records if r.get("mode") == "fallback")
    latencies_by_model: dict[str, list[int]] = {}
    for r in records:
        lat = r.get("latency_ms")
        if isinstance(lat, int) and not isinstance(lat, bool) and lat >= 0:
            latencies_by_model.setdefault(str(r.get("model", "unknown")), []).append(lat)

    lines = [
        "Sub0 Usage Summary",
        "------------------",
        f"Total runs          : {total_runs}",
        f"Zero-cost verified  : {zero_cost_count} / {total_runs}",
        f"Fallbacks           : {fallback_count}",
        f"Providers           : {', '.join(f'{k}={v}' for k, v in sorted(by_provider.items()))}",
        f"Statuses            : {', '.join(f'{k}={v}' for k, v in sorted(by_status.items()))}",
        "",
        f"{'Model':<34} {'Runs':>6} {'Avg ms':>9}",
        f"{'-' * 34} {'-' * 6} {'-' * 9}",
    ]
    for model_name, count in sorted(by_model.items(), key=lambda item: (-item[1], item[0])):
        lats = latencies_by_model.get(model_name, [])
        avg_str = f"{sum(lats) // len(lats)}" if lats else "-"
        lines.append(f"{model_name:<34} {count:>6} {avg_str:>9}")

    return "\n".join(lines)
