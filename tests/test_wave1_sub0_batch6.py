"""Wave 1 Batch 6 tests for UDP recovery (354), LLM routing (356), RPD guard (357), cache (370), LF3 RPM (397)."""

from __future__ import annotations

import sqlite3

from sub0.wave1_router_and_cache import (
    OpenRouterRpdQuotaGuard,
    PreSerializedOvernightCache,
    normalize_arctic_lf3_pump_rpm,
    select_llm_provider,
    should_rebind_udp_socket,
)


def test_0354_0356_0357_0370_0397():
    assert should_rebind_udp_socket(10054) is True
    assert should_rebind_udp_socket(10065) is True
    assert should_rebind_udp_socket(10061) is False
    assert should_rebind_udp_socket(True) is False

    assert select_llm_provider(explicit_openrouter=False, qwen4_healthy=True)["provider"] == "qwen4_local"
    assert select_llm_provider(explicit_openrouter=True, qwen4_healthy=True, openrouter_quota_ok=True)["provider"] == "openrouter"
    assert select_llm_provider(explicit_openrouter=True, qwen4_healthy=True, openrouter_quota_ok=False)["provider"] == "qwen4_local"

    conn = sqlite3.connect(":memory:")
    try:
        guard = OpenRouterRpdQuotaGuard(conn, hard_limit=50, soft_cap=45)
        for i in range(44):
            assert guard.allow_attempt("2026-12-25") is True
            status = 429 if i % 5 == 0 else 200
            res = guard.record_attempt("2026-12-25", http_status=status)
            assert res["fallback_to_qwen4"] is False
        res45 = guard.record_attempt("2026-12-25", http_status=500)
        assert res45["fallback_to_qwen4"] is True
        assert guard.allow_attempt("2026-12-25") is False
    finally:
        conn.close()

    cache = PreSerializedOvernightCache()
    b1 = cache.publish({"status": "ok"})
    assert cache.get_bytes() == (b1, 1)
    assert cache.get_bytes()[0] is b1

    ok_rpm = normalize_arctic_lf3_pump_rpm(1400)
    assert ok_rpm["effective_rpm"] == 2800 and ok_rpm["pump_failure_alert"] is False
    fail_rpm = normalize_arctic_lf3_pump_rpm(0)
    assert fail_rpm["effective_rpm"] == 0 and fail_rpm["pump_failure_alert"] is True and fail_rpm["priority"] == "P0"
