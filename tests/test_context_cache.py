"""Tests for ADK App ContextCacheConfig wiring in Sub0 CLI."""

from __future__ import annotations

import sub0.cli as sub0_cli
from sub0.agent import build_agent_tree
from sub0.config import Sub0Config


def test_build_runner_attaches_context_cache_config() -> None:
    cfg = Sub0Config()
    root = build_agent_tree(cfg)
    runner = sub0_cli._build_runner(root, app_name="sub0")
    assert runner.app is not None
    assert runner.app.name == "sub0"
    ccc = runner.app.context_cache_config
    assert ccc is not None
    assert ccc.min_tokens == 4096
    assert ccc.ttl_seconds == 600
    assert ccc.cache_intervals == 10
