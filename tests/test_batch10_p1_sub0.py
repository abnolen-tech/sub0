"""Unit tests for Batch 10 Sub0 P1/S ideas (IDEA-011, 029, 054, 067)."""

from __future__ import annotations

from sub0 import cli, verify


def test_prewarm_local_provider_check() -> None:
    assert verify.prewarm_local_provider_check(probe_fn=lambda: {"state": "ok", "active_profile": "fast"}, required_profile="fast")["ready"] is True
    fail = verify.prewarm_local_provider_check(probe_fn=lambda: {"state": "offline"})
    assert fail["ready"] is False
    assert fail["remediation"]


def test_privacy_tagged_routing_table() -> None:
    priv = verify.build_privacy_tagged_routing_table({"qwen4_local": False, "ollama_local": False, "groq_fast": True}, privacy_tag="car")
    assert priv["cloud_allowed"] is False
    assert priv["selected"] is None
    assert priv["action"] == "queue_until_local_recovers"

    pub = verify.build_privacy_tagged_routing_table({"qwen4_local": False, "groq_fast": True}, privacy_tag="public")
    assert pub["cloud_allowed"] is True
    assert pub["selected"] == "groq_fast"


def test_verify_car_buying_draft() -> None:
    ok = verify.verify_car_buying_draft(
        {"dry_run": True, "requires_confirmation": True, "target_otd": 31000.0, "subject": "Counter", "body": "SC $500 IMF applies."},
        expected_target_otd=31000.0,
        forbidden_pii=["555-1234"],
    )
    assert ok["passed"] is True

    bad = verify.verify_car_buying_draft(
        {"dry_run": False, "requires_confirmation": True, "target_otd": 32500.0, "subject": "Hi", "body": "Call 555-1234"},
        expected_target_otd=31000.0,
        forbidden_pii=["555-1234"],
    )
    assert bad["passed"] is False
    assert len(bad["issues"]) == 4


def test_format_latency_sparkline() -> None:
    line = cli.format_latency_sparkline([100, 250, 500, 150], local_count=3, fallback_count=1)
    assert line.startswith("[SUB0 $0.00] ")
    assert "local=3 fallback=1 (75% local)" in line
