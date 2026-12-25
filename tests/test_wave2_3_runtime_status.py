"""Tests for integrated Wave 2/3 Sub0 runtime status facade."""

from __future__ import annotations

import pathlib

from sub0.wave2_3_runtime_status import build_wave2_3_status_bundle


def test_build_wave2_3_status_bundle() -> None:
    repo = pathlib.Path(__file__).resolve().parents[1]
    bundle = build_wave2_3_status_bundle(
        repo_root=repo,
        uptime_seconds=2 * 86400 + 3 * 3600,
        local_calls=98,
        openrouter_calls=2,
        req_p95_ms=11.5,
        tok_per_sec=44.2,
        cpu_c=58.0,
    )
    assert bundle["prompt_version"] == "1.0.0"
    assert bundle["uptime_human"] == "2d 3h"
    assert bundle["routing"]["meets_target"] is True
    assert "sub0_qwen4_tok_per_sec 44.20" in bundle["metrics_prometheus"]
