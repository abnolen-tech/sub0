"""Integrated read-only Wave 2/3 runtime status facade for Sub0.

Wires together pure-stdlib Wave 2/3 helpers (prompt template metadata, routing split,
uptime formatter, Prometheus metrics, and dash hygiene check) with zero live I/O.
"""

from __future__ import annotations

import pathlib
from typing import Any

from sub0.wave2_batch36_ai_ops import compute_ai_routing_split, load_prompt_template
from sub0.wave2_batch37_db_telemetry import (
    find_forbidden_dashes,
    format_human_uptime,
    format_sub0_prometheus_metrics,
)
from sub0.wave3_batch41_future import scrub_demo_payload


def build_wave2_3_status_bundle(
    *,
    repo_root: pathlib.Path,
    uptime_seconds: float,
    local_calls: int = 0,
    openrouter_calls: int = 0,
    req_p95_ms: float = 0.0,
    tok_per_sec: float = 0.0,
    cpu_c: float = 0.0,
) -> dict[str, Any]:
    """Assemble a clean, dash-free, secret-free Sub0 status snapshot."""
    prompt_meta = load_prompt_template(repo_root)
    routing = compute_ai_routing_split(local_calls=local_calls, openrouter_calls=openrouter_calls)
    uptime_human = format_human_uptime(uptime_seconds)
    metrics_text = format_sub0_prometheus_metrics(
        req_p95_ms=req_p95_ms,
        openrouter_rpd=openrouter_calls,
        tok_per_sec=tok_per_sec,
        cpu_c=cpu_c,
    )
    bundle = {
        "prompt_version": prompt_meta["version"],
        "uptime_seconds": int(max(0.0, uptime_seconds)),
        "uptime_human": uptime_human,
        "routing": routing,
        "metrics_prometheus": metrics_text,
    }
    assert find_forbidden_dashes(uptime_human) == []
    return scrub_demo_payload(bundle)
