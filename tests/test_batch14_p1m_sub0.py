"""Unit tests for Batch 14 Sub0 P1/M ideas (IDEA-028, IDEA-044, IDEA-087)."""

from __future__ import annotations

from sub0 import mcp_server, verify


def test_mcp_capability_manifest_and_mutation_gate() -> None:
    manifest = mcp_server.build_mcp_capability_manifest()
    assert manifest["cost_usd"] == 0.0
    assert any(c["requires_confirmation"] for c in manifest["capabilities"])

    blocked = mcp_server.validate_mcp_mutation_gate("send_email", {"to": "d@example.test"})
    assert blocked["allowed"] is False
    assert blocked["reason"] == "confirmation_required"
    assert mcp_server.validate_mcp_mutation_gate("send_email", {"confirm": True})["allowed"] is True


def test_zero_cost_dealer_research_pipeline() -> None:
    res = mcp_server.run_zero_cost_dealer_research_pipeline(
        "2027 Kia EV3 GT AWD",
        research_fn=lambda _q: [{"vin": "V1", "otd": 34000}],
        audit_fn=lambda q: {**q, "audited": True},
    )
    assert res["count"] == 1
    assert res["outbound_email_sent"] is False
    assert res["cost_usd"] == 0.0


def test_audit_zero_cost_architecture_drift() -> None:
    clean = verify.audit_zero_cost_architecture_drift({"a.py": "import json\n"})
    assert clean["compliant"] is True
    assert clean["score"] == 100

    bad = verify.audit_zero_cost_architecture_drift(
        {"b.py": "import anthropic\nurl='https://api.openai.com/v1'\n"}
    )
    assert bad["compliant"] is False
    assert len(bad["findings"]) == 2
