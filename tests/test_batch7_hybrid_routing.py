"""Unit tests for Batch 7 Sub0 ideas (IDEA-027 & IDEA-089)."""

from __future__ import annotations

from sub0 import agent


def test_complexity_aware_router_and_accuracy() -> None:
    router = agent.ComplexityAwareRouter()
    assert router.route("Summarize this short note")["target_worker"] == "groq_fast_worker"
    assert router.route("Refactor Python JSON schema")["target_worker"] == "qwen4_local_worker"
    assert router.route("Design multi-repo security audit")["target_worker"] == "gemini_root_or_qwen4"

    router.record_outcome("structured_code_json", True)
    router.record_outcome("structured_code_json", False)
    report = router.accuracy_report()
    assert report["structured_code_json"]["total"] == 2
    assert report["structured_code_json"]["accuracy"] == 0.5


def test_run_local_draft_cloud_verify_compresses_digest() -> None:
    huge_draft = "Line of detailed code/plan\n" * 200
    seen_digests: list[str] = []

    res = agent.run_local_draft_cloud_verify(
        "Plan refactor",
        local_draft_fn=lambda _p: huge_draft,
        cloud_verify_fn=lambda d: (seen_digests.append(d) or {"verified": True, "notes": "ok"}),
        max_digest_chars=300,
    )
    assert res["verified"] is True
    assert res["cost_usd"] == 0.0
    assert res["digest_chars"] <= 300
    assert res["compression_ratio"] < 0.2
    assert len(seen_digests) == 1
