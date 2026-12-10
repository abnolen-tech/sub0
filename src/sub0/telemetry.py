"""Local JSONL run telemetry and usage summary for Sub0."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_TELEMETRY_PATH = Path(".sub0") / "runs.jsonl"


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "provider": self.provider,
            "model": self.model,
            "mode": self.mode,
            "task": self.task,
            "status": self.status,
            "zero_cost_verified": self.zero_cost_verified,
        }


def infer_provider(model: str) -> str:
    """Infer the provider name from a validated $0.00 model slug."""
    clean = (model or "").strip()
    if clean.startswith("groq/"):
        return "groq"
    if clean.startswith("openrouter/"):
        return "openrouter"
    if clean.startswith(("ollama/", "ollama_chat/")):
        return "ollama"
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
    )
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry.to_dict()) + "\n")
    return entry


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
    by_status: Counter[str] = Counter(str(r.get("status", "unknown")) for r in records)

    lines = [
        "Sub0 Usage Summary",
        "------------------",
        f"Total runs          : {total_runs}",
        f"Zero-cost verified  : {zero_cost_count} / {total_runs}",
        f"Statuses            : {', '.join(f'{k}={v}' for k, v in sorted(by_status.items()))}",
        "",
        f"{'Model':<34} {'Runs':>6}",
        f"{'-' * 34} {'-' * 6}",
    ]
    for model_name, count in sorted(by_model.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"{model_name:<34} {count:>6}")

    return "\n".join(lines)
