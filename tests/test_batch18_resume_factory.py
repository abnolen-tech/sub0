"""Unit tests for IDEA-047 Sub0 Orchestrated Multi-Variant Resume Factory."""

from __future__ import annotations

from sub0.agent import run_multi_variant_resume_factory


def test_multi_variant_resume_factory_halts_on_failure() -> None:
    res = run_multi_variant_resume_factory(
        [{"role": "AI Engineer"}, {"role": "ML Ops"}, {"role": "Data Eng"}],
        tailor_fn=lambda v: {"role": v["role"], "ok": v["role"] != "ML Ops"},
        verify_fn=lambda a: {"passed": a["ok"]},
    )
    assert res["halted"] is True
    assert len(res["passed_variants"]) == 1
    assert len(res["failed_variants"]) == 1
    assert res["external_upload"] is False
    assert res["cost_usd"] == 0.0
