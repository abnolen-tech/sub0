"""Deep behavioral edge-case matrices for Wave 5 Shard 2 (Epics 55-60)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from sub0.rate_limiter import (
    DeploymentEndpoint,
    LocalFirstRouterV5,
    OpenRouterFreeRateLimiter,
    QWEN4_MODEL_ID,
)
from sub0.schedule_conflict_engine import (
    EASTERN_TZ,
    FlexShift,
    evaluate_shift_candidate,
    parse_ics_events,
    pay_week_bounds,
)
from sub0.subscription_ledger import (
    BankApiForbiddenError,
    CashEnvelopeEntry,
    SubscriptionLedger,
    SubscriptionRecord,
    WarrantyRecord,
    assert_manual_only_payload,
    detect_bundle_overlaps,
    seed_household_subscriptions,
)
from sub0.supply_chain_guard import (
    DependencyEntry,
    audit_all_repos,
    evaluate_dependency,
    parse_dockerfile_text,
    parse_gradle_kts_text,
    parse_requirements_text,
)


# ---------------------------------------------------------------------------
# A. Deep LocalFirstRouterV5 pre-call, fallback, and recovery matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("no_proxy_val", ["", "internal.local", "127.0.0.1", "localhost", "127.0.0.1,localhost", "localhost,127.0.0.1,10.0.0.1"])
def test_router_no_proxy_requirement_matrix(no_proxy_val: str) -> None:
    expected_local = ("127.0.0.1" in no_proxy_val) and ("localhost" in no_proxy_val)
    router = LocalFirstRouterV5(
        qwen4_health_fn=lambda: True,
        env={"NO_PROXY": no_proxy_val} if no_proxy_val else {},
    )
    dec = router.route_request("test", max_output_tokens=128, require_no_proxy=True)
    if expected_local:
        assert dec.selected == "local_qwen4"
    else:
        assert dec.selected == "openrouter_free"


@pytest.mark.parametrize("local_healthy", [True, False])
@pytest.mark.parametrize("prompt_tok", [50, 2000, 35000])
@pytest.mark.parametrize("require_np", [False, True])
def test_router_routing_truth_table(local_healthy: bool, prompt_tok: int, require_np: bool) -> None:
    router = LocalFirstRouterV5(
        qwen4_health_fn=lambda: local_healthy,
        env={"NO_PROXY": "127.0.0.1,localhost"},
    )
    dec = router.route_request(prompt_tokens=prompt_tok, max_output_tokens=512, require_no_proxy=require_np)
    assert dec.cost_usd == 0.0
    if local_healthy and (prompt_tok + 512) <= 32768:
        assert dec.selected == "local_qwen4"
    else:
        assert dec.selected == "openrouter_free"


@pytest.mark.parametrize("max_out", [256, 1024, 2048, 4096, 4097, 8192])
def test_router_output_token_cap_matrix(max_out: int) -> None:
    router = LocalFirstRouterV5(qwen4_health_fn=lambda: True)
    chk = router.pre_call_check("local_qwen4", prompt_tokens=100, max_output_tokens=max_out)
    assert chk.passed is (max_out <= 4096)


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://10.0.0.5:8080/v1",
        "http://172.16.0.10:8080/v1",
        "http://192.168.0.100:8080/v1",
        "http://100.94.177.25:8080/v1",
        "https://qwen.example.org/v1",
        "http://0.0.0.0:8080/v1",
    ],
)
def test_local_endpoint_blocks_non_loopback_ips(bad_url: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        DeploymentEndpoint(
            name="lan_local",
            model=QWEN4_MODEL_ID,
            base_url=bad_url,
            context_window=32768,
            is_local=True,
        )


@pytest.mark.parametrize("bad_fail_count", [0, -1, -5])
def test_endpoint_rejects_nonpositive_allowed_fails(bad_fail_count: int) -> None:
    with pytest.raises(ValueError, match="allowed_fails"):
        DeploymentEndpoint(
            name="bad_ep",
            model=QWEN4_MODEL_ID,
            base_url="http://127.0.0.1:8080/v1",
            context_window=32768,
            is_local=True,
            allowed_fails=bad_fail_count,
        )


@pytest.mark.parametrize("rpm_limit", [1, 3, 5, 10])
def test_openrouter_limiter_blocks_immediately_after_rpm_limit(rpm_limit: int) -> None:
    now = [100.0]
    lim = OpenRouterFreeRateLimiter(rpm_limit=rpm_limit, rpd_limit=50, now_fn=lambda: now[0])
    for _ in range(rpm_limit):
        assert lim.acquire().allowed is True
    denied = lim.acquire()
    assert denied.allowed is False
    assert denied.reason == "rpm_exceeded"
    now[0] += 61.0
    assert lim.acquire().allowed is True


# ---------------------------------------------------------------------------
# B. Deep Supply-Chain parsing & policy matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("image_line", "expect_warning"),
    [
        ("FROM python:3.12-slim", False),
        ("FROM python:3.12.8-alpine", False),
        ("FROM python:latest", True),
        ("FROM python", True),
        ("FROM alpine@sha256:0123456789abcdef", False),
        ("FROM scratch", False),
        ("FROM ghcr.io/org/app:1.2.3", False),
        ("FROM ghcr.io/org/app:latest", True),
        ("FROM ghcr.io/org/app", True),
        ("FROM --platform=linux/amd64 debian:13.8-slim", False),
    ],
)
def test_dockerfile_pin_audit_matrix(image_line: str, expect_warning: bool) -> None:
    deps = parse_dockerfile_text(image_line, repo="r", file_label="Dockerfile")
    findings = [f for d in deps for f in evaluate_dependency(d)]
    has_warn = any(f.code == "UNPINNED_DOCKER_IMAGE" for f in findings)
    assert has_warn is expect_warning


@pytest.mark.parametrize(
    ("gradle_line", "expect_warning"),
    [
        ('implementation("com.squareup.okhttp3:okhttp:4.12.0")', False),
        ('implementation("androidx.core:core-ktx:1.15.0")', False),
        ('implementation("com.example:lib:1.+")', True),
        ('implementation("com.example:lib:+")', True),
        ('implementation("com.example:lib:latest.release")', True),
        ('implementation("com.example:lib:latest.integration")', True),
        ('testImplementation("junit:junit:4.13.2")', False),
        ('testImplementation("junit:junit:4.+")', True),
    ],
)
def test_gradle_dynamic_version_matrix(gradle_line: str, expect_warning: bool) -> None:
    deps = parse_gradle_kts_text(gradle_line, repo="r", file_label="build.gradle.kts")
    findings = [f for d in deps for f in evaluate_dependency(d)]
    has_warn = any(f.code == "DYNAMIC_GRADLE_VERSION" for f in findings)
    assert has_warn is expect_warning


@pytest.mark.parametrize(
    ("req_line", "expect_code"),
    [
        ("requests==2.32.3", None),
        ("pydantic>=2.7.0", None),
        ("httpx~=0.27.0", None),
        ("flask", "UNPINNED_DEPENDENCY"),
        ("django<5.0", "MISSING_EXACT_OR_FLOOR_PIN"),
        ("litellm==1.82.7", "COMPROMISED_VERSION"),
        ("litellm==1.82.8", "COMPROMISED_VERSION"),
        ("litellm>=1.82.7", "COMPROMISED_VERSION"),
        ("litellm>=1.84.0", None),
        ("eufy-mega-security==0.1.316", "BELOW_CVE_FLOOR"),
        ("eufy-mega-security==0.1.317", None),
        ("go2rtc==1.10.5", "BELOW_CVE_FLOOR"),
        ("go2rtc==1.11.0", None),
    ],
)
def test_requirements_line_audit_matrix(req_line: str, expect_code: str | None) -> None:
    deps = parse_requirements_text(req_line, repo="r", file_label="requirements.txt")
    assert len(deps) == 1
    codes = {f.code for f in evaluate_dependency(deps[0])}
    if expect_code is None:
        assert codes == set()
    else:
        assert expect_code in codes


def test_audit_all_repos_report_schema_and_cve_keys() -> None:
    rep = audit_all_repos()
    for key in (
        "schema_version",
        "checked_utc",
        "repos_scanned",
        "files_scanned",
        "dependencies_audited",
        "cve_floors",
        "compromised_blocklist",
        "violation_count",
        "advisory_count",
        "ok",
    ):
        assert key in rep
    assert rep["ok"] is True
    assert rep["violation_count"] == 0


# ---------------------------------------------------------------------------
# C. Deep RFC 5545 .ics & shift conflict matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("byday", "expected_count"),
    [
        ("MO", 2),
        ("MO,WE", 4),
        ("MO,WE,FR", 6),
        ("TU,TH", 4),
        ("SA,SU", 4),
    ],
)
def test_ics_weekly_byday_expansion_matrix(byday: str, expected_count: int) -> None:
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            f"UID:byday-{byday}",
            "SUMMARY:Study Block",
            "DTSTART;TZID=America/New_York:20270201T180000",
            "DURATION:PT1H",
            f"RRULE:FREQ=WEEKLY;BYDAY={byday};UNTIL=20270214T235959",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    events = parse_ics_events(ics, range_start=date(2027, 2, 1), range_end=date(2027, 2, 28))
    assert len(events) == expected_count


@pytest.mark.parametrize("interval", [1, 2, 3])
def test_ics_weekly_interval_matrix(interval: int) -> None:
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            f"UID:int-{interval}",
            "SUMMARY:Recurring Lab",
            "DTSTART;TZID=America/New_York:20270118T100000",
            "DURATION:PT2H",
            f"RRULE:FREQ=WEEKLY;INTERVAL={interval};COUNT=3",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    events = parse_ics_events(ics, range_start=date(2027, 1, 1), range_end=date(2027, 6, 1))
    assert len(events) == 3
    gaps = {(events[i + 1].start.date() - events[i].start.date()).days for i in range(2)}
    assert gaps == {7 * interval}


@pytest.mark.parametrize(
    ("rest_gap_hours", "expect_violation"),
    [
        (0.0, True),
        (4.0, True),
        (7.5, True),
        (7.9, True),
        (8.0, False),
        (9.5, False),
        (12.0, False),
    ],
)
def test_shift_rest_gap_boundary_matrix(rest_gap_hours: float, expect_violation: bool) -> None:
    base_end = datetime(2027, 2, 1, 22, 0, tzinfo=EASTERN_TZ)
    prev = FlexShift("prev", base_end - timedelta(hours=5), base_end)
    cand_start = base_end + timedelta(hours=rest_gap_hours)
    cand = FlexShift("cand", cand_start, cand_start + timedelta(hours=4))
    ev = evaluate_shift_candidate(cand, course_events=[], existing_shifts=[prev], min_rest_hours=8.0)
    codes = {c["code"] for c in ev["conflicts"]}
    if rest_gap_hours == 0.0:
        assert "BELOW_MIN_REST" in codes
    else:
        assert ("BELOW_MIN_REST" in codes) is expect_violation


@pytest.mark.parametrize(
    ("dur_str", "expected_minutes"),
    [
        ("PT30M", 30),
        ("PT1H", 60),
        ("PT1H55M", 115),
        ("PT2H15M", 135),
        ("P1D", 1440),
    ],
)
def test_ics_duration_format_matrix(dur_str: str, expected_minutes: int) -> None:
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            f"UID:dur-{dur_str}",
            "SUMMARY:Timed Event",
            "DTSTART;TZID=America/New_York:20270210T090000",
            f"DURATION:{dur_str}",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    events = parse_ics_events(ics)
    assert len(events) == 1
    assert int((events[0].end - events[0].start).total_seconds() // 60) == expected_minutes


@pytest.mark.parametrize("month", range(1, 13))
def test_pay_week_bounds_valid_across_all_12_months_2027(month: int) -> None:
    d = date(2027, month, 15)
    start, end = pay_week_bounds(d)
    assert start.weekday() == 4
    assert end.weekday() == 3
    assert start <= d <= end


# ---------------------------------------------------------------------------
# D. Deep Subscription Ledger, Warranty, Envelope & JSON integrity matrix
# ---------------------------------------------------------------------------


def test_ledger_upsert_idempotency_and_json_export(tmp_path: Path) -> None:
    db = tmp_path / "ledger.db"
    with SubscriptionLedger(db) as ledger:
        ledger.seed_defaults()
        ledger.seed_defaults()  # idempotent
        assert len(ledger.list_subscriptions()) == 5
        assert len(ledger.list_warranties()) == 1
        raw_json = ledger.export_json(as_of=date(2027, 2, 1))
        parsed = json.loads(raw_json)
        assert parsed["bank_apis_enabled"] is False
        assert parsed["external_currency_api"] is False
        assert parsed["mode"] == "manual_local_only"
        assert parsed["subscription_count"] == 5


@pytest.mark.parametrize(
    ("deposit", "withdrawal", "expected_balance"),
    [
        (500.0, 0.0, 500.0),
        (500.0, 120.5, 379.5),
        (1000.0, 250.25, 749.75),
        (250.0, 250.0, 0.0),
    ],
)
def test_cash_envelope_net_balance_matrix(deposit: float, withdrawal: float, expected_balance: float) -> None:
    with SubscriptionLedger() as ledger:
        ledger.add_envelope_entry(
            CashEnvelopeEntry("d1", date(2027, 1, 10), "fedex_flex_income", deposit, "Shift deposit")
        )
        ledger.add_envelope_entry(
            CashEnvelopeEntry("w1", date(2027, 1, 12), "fedex_flex_income", -withdrawal, "Transfer to reserve")
        )
        assert ledger.envelope_summary()["fedex_flex_income"]["balance_usd"] == expected_balance


@pytest.mark.parametrize(
    "bad_nested",
    [
        {"items": ["https://api.plaid.com/accounts"]},
        {"items": [{"client_secret": "x"}]},
        {"outer": {"inner": {"swift_bic": "BOFAUS3N"}}},
        {"outer": {"url": "https://api.fixer.io/convert"}},
        {"outer": {"note": "use api.openai.com"}},
    ],
)
def test_assert_manual_only_blocks_nested_lists_and_dicts(bad_nested: dict) -> None:
    with pytest.raises(BankApiForbiddenError):
        assert_manual_only_payload(bad_nested)


def test_detect_bundle_overlaps_ignores_inactive_subscriptions() -> None:
    subs = seed_household_subscriptions()
    updated = [
        SubscriptionRecord(
            sub_id=s.sub_id,
            name=s.name,
            owner=s.owner,
            category=s.category,
            billing_cycle=s.billing_cycle,
            amount_usd=s.amount_usd,
            next_renewal_date=s.next_renewal_date,
            cancel_by_date=s.cancel_by_date,
            refund_window_days=s.refund_window_days,
            bundle_group=s.bundle_group,
            active=(s.sub_id != "gta-plus"),
            notes=s.notes,
        )
        for s in subs
    ]
    assert detect_bundle_overlaps(updated) == []


def test_warranty_upsert_and_listing_order() -> None:
    with SubscriptionLedger() as ledger:
        ledger.upsert_warranty(
            WarrantyRecord("w-later", "HVAC Unit", date(2026, 1, 1), date(2036, 1, 1), "Installer A")
        )
        ledger.upsert_warranty(
            WarrantyRecord("w-soon", "Garage Opener", date(2025, 1, 1), date(2028, 1, 1), "Installer B")
        )
        items = ledger.list_warranties()
        assert [w.warranty_id for w in items] == ["w-soon", "w-later"]
