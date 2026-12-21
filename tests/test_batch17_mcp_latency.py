"""Unit tests for IDEA-068 MCP Tool Latency Summary Command."""

from __future__ import annotations

from sub0.mcp_server import MCPToolLatencyTracker


def test_mcp_tool_latency_tracker() -> None:
    t = MCPToolLatencyTracker()
    t.record("run_sub0", 100.0, ok=True)
    t.record("run_sub0", 200.0, ok=True)
    t.record("run_sub0", 300.0, ok=False)
    s = t.summary()
    assert s["run_sub0"]["calls"] == 3
    assert s["run_sub0"]["median_ms"] == 200.0
    assert s["run_sub0"]["errors"] == 1
