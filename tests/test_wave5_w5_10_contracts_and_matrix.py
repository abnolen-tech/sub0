"""Wave 5 Phase W5-10: Cross-repo contract compiler & thorough behavioral matrices (Epics 55-60)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from sub0.contract_compiler import compile_contract_graph
from sub0.rate_limiter import (
    CooldownTracker,
    DeploymentEndpoint,
    LocalFirstRouterV5,
    OpenRouterFreeRateLimiter,
    QWEN4_MODEL_ID,
)
from sub0.schedule_conflict_engine import (
    EASTERN_TZ,
    FEDEX_HARD_CAP_HOURS,
    FlexShift,
    WorkAheadBlockedError,
    assert_no_work_ahead,
    evaluate_shift_candidate,
    expand_gtc_courses_in_range,
    find_conflict_free_windows,
    pay_week_bounds,
    summarize_pay_week,
    validate_mercury_clock_window,
)
from sub0.subscription_ledger import (
    BILLING_CYCLES_PER_YEAR,
    BankApiForbiddenError,
    CashEnvelopeEntry,
    HOUSEHOLD_MEMBERS,
    SubscriptionLedger,
    SubscriptionRecord,
    assert_manual_only_payload,
    build_renewal_alerts,
    compute_household_split,
    seed_household_subscriptions,
)
from sub0.supply_chain_guard import (
    DependencyEntry,
    audit_all_repos,
    check_cve_floor_versions,
    evaluate_dependency,
    parse_version_tuple,
    specifier_allows_version,
)


def test_contract_compiler_v5_emits_zero_drift_graph(tmp_path: Path) -> None:
    out_file = tmp_path / "contract_graph.json"
    graph = compile_contract_graph(out_path=out_file)
    assert graph["schema_version"] == 5
    assert graph["ok"] is True
    assert graph["drift_errors"] == 0
    assert graph["node_count"] >= 90
    names = {c["name"] for c in graph["contracts"]}
    for required in (
        "DeploymentEndpoint",
        "RouteDecision",
        "PreCallCheckResult",
        "SupplyChainFinding",
        "CalendarOccurrence",
        "FlexShift",
        "SubscriptionRecord",
        "CashEnvelopeEntry",
        "NutReading",
        "WhisperTranscript",
        "Qwen4MtpProfile",
    ):
        assert required in names
    assert out_file.is_file()


# ---------------------------------------------------------------------------
# 1. LocalFirstRouterV5 combinatorial matrix (threshold / context / proxy)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("allowed_fails", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("cooldown_sec", [5.0, 15.0, 30.0, 60.0])
def test_cooldown_tracker_threshold_and_cooldown_matrix(allowed_fails: int, cooldown_sec: float) -> None:
    now = [100.0]
    tr = CooldownTracker(allowed_fails=allowed_fails, cooldown_time=cooldown_sec, now_fn=lambda: now[0])
    for i in range(allowed_fails - 1):
        st = tr.record_failure(error_kind="timeout", detail=f"fail-{i}")
        assert st == "CLOSED"
        assert tr.allow_call() is True
    assert tr.record_failure(error_kind="timeout", detail="trip") == "OPEN"
    assert tr.allow_call() is False
    now[0] += cooldown_sec - 0.1
    assert tr.state == "OPEN"
    now[0] += 0.2
    assert tr.state == "HALF_OPEN"
    assert tr.allow_call(claim_probe=True) is True
    tr.record_success()
    assert tr.state == "CLOSED"


@pytest.mark.parametrize(
    ("prompt_tokens", "out_tokens", "expected_target", "expected_fallback"),
    [
        (500, 512, "local_qwen4", False),
        (4096, 1024, "local_qwen4", False),
        (16384, 2048, "local_qwen4", False),
        (28672, 4096, "local_qwen4", False),
        (28673, 4096, "openrouter_free", True),
        (32768, 1024, "openrouter_free", True),
        (60000, 4096, "openrouter_free", True),
        (120000, 4096, "openrouter_free", True),
        (130000, 4096, None, True),
    ],
)
def test_router_context_window_boundary_matrix(
    prompt_tokens: int,
    out_tokens: int,
    expected_target: str | None,
    expected_fallback: bool,
) -> None:
    router = LocalFirstRouterV5(
        qwen4_health_fn=lambda: True,
        env={"NO_PROXY": "127.0.0.1,localhost"},
    )
    decision = router.route_request(prompt_tokens=prompt_tokens, max_output_tokens=out_tokens)
    assert decision.selected == expected_target
    assert decision.context_fallback_triggered is expected_fallback
    assert decision.cost_usd == 0.0


@pytest.mark.parametrize(
    ("exc", "expected_kind"),
    [
        (TimeoutError("connect timed out"), "timeout"),
        (ConnectionRefusedError("connection refused"), "connection"),
        (RuntimeError("HTTP 429 rate limit reached"), "rate_limit"),
        (ValueError("context window length overflow"), "context_window"),
        (RuntimeError("unexpected internal fault"), "error"),
        (OSError("network unreachable"), "connection"),
    ],
)
def test_router_error_classification_matrix(exc: Exception, expected_kind: str) -> None:
    router = LocalFirstRouterV5(allowed_fails=5, qwen4_health_fn=lambda: True)

    def boom(_p: str) -> str:
        raise exc

    res = router.execute("probe", callables={"local_qwen4": boom, "openrouter_free": lambda _p: "ok"})
    assert res["ok"] is True
    assert res["deployment"] == "openrouter_free"
    assert res["attempts"][0]["error_kind"] == expected_kind


@pytest.mark.parametrize(
    "bad_model",
    [
        "openai/gpt-4.1",
        "openai/gpt-5",
        "anthropic/claude-sonnet-4",
        "google/gemini-4-neon",
        "google/gemini-2.5-pro",
        "google/gemini-ultra",
        "google/o3-mini",
        "openai/o1-preview",
        "google/imagen-3",
        "google/veo-2",
    ],
)
def test_deployment_endpoint_paid_model_denylist_matrix(bad_model: str) -> None:
    with pytest.raises(ValueError, match="paid model"):
        DeploymentEndpoint(
            name="bad",
            model=bad_model,
            base_url="https://example.com/v1",
            context_window=8192,
            is_local=False,
        )


@pytest.mark.parametrize(
    "local_url",
    [
        "http://127.0.0.1:8080/v1",
        "http://localhost:8080/v1",
        "http://[::1]:8080/v1",
    ],
)
def test_deployment_endpoint_accepts_loopback_matrix(local_url: str) -> None:
    dep = DeploymentEndpoint(
        name="ok_local",
        model=QWEN4_MODEL_ID,
        base_url=local_url,
        context_window=32768,
        is_local=True,
    )
    assert dep.cost_per_call_usd == 0.0


# ---------------------------------------------------------------------------
# 2. Supply-Chain Pin & Dec 2026 CVE Floor matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pkg", "ver", "should_pass"),
    [
        ("home_assistant_core", "2026.11.0", False),
        ("home_assistant_core", "2026.12.1", False),
        ("home_assistant_core", "2026.12.2", True),
        ("home_assistant_core", "2026.12.5", True),
        ("go2rtc", "1.10.0", False),
        ("go2rtc", "1.10.99", False),
        ("go2rtc", "1.11.0", True),
        ("go2rtc", "1.12.1", True),
        ("eufy_mega_security", "0.1.315", False),
        ("eufy_mega_security", "0.1.316", False),
        ("eufy_mega_security", "0.1.317", True),
        ("eufy_mega_security", "0.2.0", True),
        ("tailscale", "1.104.0", False),
        ("tailscale", "1.106.4", False),
        ("tailscale", "1.106.5", True),
        ("tailscale", "1.108.2", True),
        ("llama_cpp", "b12000", False),
        ("llama_cpp", "b12657", False),
        ("llama_cpp", "b12658", True),
        ("llama_cpp", "b13267", True),
    ],
)
def test_cve_floor_boundary_matrix(pkg: str, ver: str, should_pass: bool) -> None:
    findings = check_cve_floor_versions({pkg: ver})
    assert (len(findings) == 0) is should_pass


@pytest.mark.parametrize(
    ("spec", "target", "expected"),
    [
        ("==1.82.7", "1.82.7", True),
        ("==1.82.7", "1.82.8", False),
        (">=1.82.7,<=1.82.8", "1.82.8", True),
        (">1.82.8", "1.82.8", False),
        (">1.82.8", "1.82.9", True),
        (">=1.80,<1.82.7", "1.82.7", False),
        ("~=1.82.7", "1.82.8", True),
        ("~=1.82.7", "1.83.0", False),
        ("==1.82.*", "1.82.7", True),
        ("==1.82.*", "1.83.0", False),
        ("!=1.82.7,!=1.82.8,>=1.82.0", "1.82.7", False),
        ("!=1.82.7,!=1.82.8,>=1.82.0", "1.82.9", True),
    ],
)
def test_specifier_matching_matrix(spec: str, target: str, expected: bool) -> None:
    assert specifier_allows_version(spec, target) is expected


@pytest.mark.parametrize(
    ("pkg_name", "spec", "expected_code"),
    [
        ("litellm", "==1.82.7", "COMPROMISED_VERSION"),
        ("LiteLLM", "==1.82.8", "COMPROMISED_VERSION"),
        ("litellm", ">=1.82.0", "COMPROMISED_VERSION"),
        ("litellm", "", "COMPROMISED_VERSION_UNPINNED"),
        ("go2rtc", "==1.10.9", "BELOW_CVE_FLOOR"),
        ("tailscale", ">=1.105.0", "BELOW_CVE_FLOOR"),
        ("requests", "", "UNPINNED_DEPENDENCY"),
        ("requests", "<3.0", "MISSING_EXACT_OR_FLOOR_PIN"),
    ],
)
def test_evaluate_dependency_finding_codes_matrix(pkg_name: str, spec: str, expected_code: str) -> None:
    dep = DependencyEntry("repo", "requirements.txt", "python", pkg_name, spec)
    codes = {f.code for f in evaluate_dependency(dep)}
    assert expected_code in codes


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("b12657", "b12658"),
        ("1.10.9", "1.11.0"),
        ("0.1.316", "0.1.317"),
        ("1.106.4", "1.106.5"),
        ("2026.12.1", "2026.12.2"),
    ],
)
def test_parse_version_tuple_ordering_matrix(left: str, right: str) -> None:
    assert parse_version_tuple(left) < parse_version_tuple(right)


# ---------------------------------------------------------------------------
# 3. GTC Spring 2027 16-week term & FedEx flex-shift matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("week_idx", range(16))
def test_gtc_spring_2027_full_16_week_term_windows_conflict_free(week_idx: int) -> None:
    friday = date(2027, 1, 15) + timedelta(weeks=week_idx)
    thursday = friday + timedelta(days=6)
    events = expand_gtc_courses_in_range(friday, thursday)
    if week_idx < 15:
        # Full instruction weeks: Monday CPT-209-W18 and Thursday CPT-127-W42.
        assert len(events) == 2
        assert {e.course_code for e in events} == {"CPT-209-W18", "CPT-127-W42"}
    else:
        # Week 15 ends on Thu 2027-05-06 after term_end 2027-05-03: only Mon CPT-209-W18 remains.
        assert len(events) == 1
        assert events[0].course_code == "CPT-209-W18"

    # Verify Claim-A-Shift finds >=1 clean 5h window on both lecture days.
    mon = friday + timedelta(days=3)
    mon_windows = find_conflict_free_windows(mon, course_events=events, slot_hours=5.0)
    thu_windows = find_conflict_free_windows(thursday, course_events=events, slot_hours=5.0)
    assert len(mon_windows) >= 1
    assert len(thu_windows) >= 1

    # Pick first Monday and Thursday clean windows and confirm pay-week summary.
    s_mon = FlexShift(
        f"mon-w{week_idx}",
        datetime.fromisoformat(mon_windows[0]["start"]),
        datetime.fromisoformat(mon_windows[0]["end"]),
    )
    s_thu = FlexShift(
        f"thu-w{week_idx}",
        datetime.fromisoformat(thu_windows[0]["start"]),
        datetime.fromisoformat(thu_windows[0]["end"]),
    )
    summary = summarize_pay_week(mon, shifts=[s_mon, s_thu], course_events=events)
    assert summary["pay_week_start"] == friday.isoformat()
    assert summary["pay_week_end"] == thursday.isoformat()
    assert summary["total_shift_hours"] == 10.0
    assert summary["cap_violations"] == []


@pytest.mark.parametrize("day_offset", range(7))
def test_pay_week_bounds_invariant_for_every_weekday(day_offset: int) -> None:
    d = date(2027, 2, 5) + timedelta(days=day_offset)
    start, end = pay_week_bounds(d)
    assert start.weekday() == 4  # Friday
    assert end.weekday() == 3  # Thursday
    assert (end - start).days == 6
    assert start <= d <= end


@pytest.mark.parametrize(
    ("in_off", "out_off", "expected_ok"),
    [
        (-6, 0, False),
        (-5, 0, True),
        (0, 0, True),
        (5, 5, True),
        (0, 6, False),
        (6, -6, False),
        (-3, 4, True),
        (5, -5, True),
    ],
)
def test_mercury_clock_window_boundary_matrix(in_off: int, out_off: int, expected_ok: bool) -> None:
    st = datetime(2027, 1, 20, 13, 0, tzinfo=EASTERN_TZ)
    en = datetime(2027, 1, 20, 18, 0, tzinfo=EASTERN_TZ)
    res = validate_mercury_clock_window(
        st,
        st + timedelta(minutes=in_off),
        en,
        en + timedelta(minutes=out_off),
    )
    assert res["ok"] is expected_ok


@pytest.mark.parametrize(
    ("hours", "expect_target", "expect_cap_fail"),
    [
        (3.5, False, False),
        (4.0, True, False),
        (5.0, True, False),
        (6.0, True, False),
        (7.5, False, False),
        (8.0, False, True),
        (9.5, False, True),
    ],
)
def test_shift_duration_target_and_cap_matrix(hours: float, expect_target: bool, expect_cap_fail: bool) -> None:
    st = datetime(2027, 1, 19, 8, 0, tzinfo=EASTERN_TZ)
    cand = FlexShift("s-dur", st, st + timedelta(hours=hours))
    ev = evaluate_shift_candidate(cand, course_events=[])
    assert ev["in_target_band"] is expect_target
    has_cap = any(c["code"] == "EXCEEDS_8H_CAP" for c in ev["conflicts"])
    assert has_cap is expect_cap_fail
    assert FEDEX_HARD_CAP_HOURS == 8.0


@pytest.mark.parametrize("course", ["ENG-101-W01", "SOC-101-W04"])
@pytest.mark.parametrize("days_early", [1, 2, 7, 14, 30])
def test_forbid_working_ahead_matrix(course: str, days_early: int) -> None:
    rel = date(2027, 3, 15)
    with pytest.raises(WorkAheadBlockedError):
        assert_no_work_ahead(course, module_release_date=rel, planned_work_date=rel - timedelta(days=days_early))


# ---------------------------------------------------------------------------
# 4. Manual Subscription Ledger & Bank-API Blocklist matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cycle,factor", list(BILLING_CYCLES_PER_YEAR.items()))
def test_billing_cycle_normalization_matrix(cycle: str, factor: float) -> None:
    rec = SubscriptionRecord(
        sub_id=f"sub-{cycle}",
        name="Manual Test",
        owner="Andrew",
        category="tools",
        billing_cycle=cycle,
        amount_usd=10.0,
        next_renewal_date=date(2027, 6, 1),
    )
    assert rec.annual_cost_usd == round(10.0 * factor, 2)
    assert rec.monthly_equivalent_usd == round((10.0 * factor) / 12.0, 2)


@pytest.mark.parametrize(
    "blocked_url",
    [
        "https://production.plaid.com/link/token/create",
        "https://sandbox.plaid.com/transactions/sync",
        "https://beta-bridge.simplefin.org/simplefin/accounts",
        "https://api.yodlee.com/ysl/accounts",
        "https://api.finicity.com/aggregation/v1",
        "https://api.mx.com/users",
        "https://api.teller.io/accounts",
        "https://openexchangerates.org/api/latest.json",
        "https://api.fixer.io/latest",
        "https://api.openai.com/v1/chat/completions",
        "https://api.anthropic.com/v1/messages",
    ],
)
def test_manual_ledger_blocks_all_external_bank_fx_ai_urls(blocked_url: str) -> None:
    with pytest.raises(BankApiForbiddenError):
        assert_manual_only_payload({"notes": f"fetch from {blocked_url}"})


@pytest.mark.parametrize(
    "blocked_key",
    [
        "plaid_client",
        "simplefin_key",
        "routing_number",
        "account_number",
        "iban",
        "swift_bic",
        "oauth_token",
        "access_token",
        "public_token",
        "client_secret",
        "api_key",
        "fx_api_url",
        "currency_api_key",
        "bearer",
    ],
)
def test_manual_ledger_blocks_all_credential_and_bank_keys(blocked_key: str) -> None:
    with pytest.raises(BankApiForbiddenError):
        assert_manual_only_payload({blocked_key: "redacted"})


@pytest.mark.parametrize(
    ("days_ahead", "expected_urgency"),
    [
        (0, "CRITICAL"),
        (3, "CRITICAL"),
        (7, "CRITICAL"),
        (8, "HIGH"),
        (30, "HIGH"),
        (31, "MEDIUM"),
        (90, "MEDIUM"),
        (91, "INFO"),
        (300, "INFO"),
    ],
)
def test_renewal_alert_urgency_band_matrix(days_ahead: int, expected_urgency: str) -> None:
    as_of = date(2027, 1, 1)
    target = as_of + timedelta(days=days_ahead)
    sub = SubscriptionRecord(
        sub_id="u-test",
        name="Urgency Test",
        owner="Andrew",
        category="misc",
        billing_cycle="annual",
        amount_usd=12.0,
        next_renewal_date=target,
    )
    alerts = build_renewal_alerts([sub], as_of=as_of, horizon_days=365)
    assert len(alerts) == 1
    assert alerts[0].urgency == expected_urgency
    assert alerts[0].days_remaining == days_ahead


@pytest.mark.parametrize("member", HOUSEHOLD_MEMBERS)
def test_household_member_envelope_and_split_matrix(member: str) -> None:
    with SubscriptionLedger() as ledger:
        ledger.seed_defaults()
        ledger.add_envelope_entry(
            CashEnvelopeEntry(
                entry_id=f"env-{member}",
                entry_date=date(2027, 2, 1),
                envelope="car_reserve",
                amount_usd=500.0,
                description="Manual cash envelope note",
                owner=member,
                goal_usd=5000.0,
            )
        )
        split = compute_household_split(ledger.list_subscriptions())
        assert member in split
        assert ledger.envelope_summary()["car_reserve"]["progress_pct"] == 10.0


@pytest.mark.parametrize(
    ("goal_usd", "deposit", "expected_pct"),
    [
        (0.0, 250.0, 0.0),
        (1000.0, 250.0, 25.0),
        (1000.0, 1000.0, 100.0),
        (1000.0, 1500.0, 100.0),
        (25000.0, 5000.0, 20.0),
    ],
)
def test_envelope_goal_progress_matrix(goal_usd: float, deposit: float, expected_pct: float) -> None:
    with SubscriptionLedger() as ledger:
        ledger.add_envelope_entry(
            CashEnvelopeEntry(
                entry_id="g1",
                entry_date=date(2027, 2, 1),
                envelope="house_move_reserve",
                amount_usd=deposit,
                description="Manual reserve deposit",
                goal_usd=goal_usd,
            )
        )
        assert ledger.envelope_summary()["house_move_reserve"]["progress_pct"] == expected_pct


def test_cross_module_shard2_supply_chain_and_router_integration() -> None:
    sc_report = audit_all_repos()
    assert sc_report["ok"] is True
    assert sc_report["violation_count"] == 0

    limiter = OpenRouterFreeRateLimiter()
    router = LocalFirstRouterV5(
        qwen4_health_fn=lambda: True,
        openrouter_limiter=limiter,
        env={"NO_PROXY": "127.0.0.1,localhost"},
    )
    subs_report_ctx = seed_household_subscriptions()
    prompt = f"Summarize {len(subs_report_ctx)} manual subscriptions with zero bank APIs."
    res = router.execute(prompt, callables={"local_qwen4": lambda p: f"local-ok:{len(p)}"})
    assert res["ok"] is True
    assert res["cost_usd"] == 0.0
    assert res["deployment"] == "local_qwen4"
