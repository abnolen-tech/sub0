"""Behavioral tests for Wave 5 Phase W5-9: Manual Subscription, Envelope & Warranty Ledger."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from sub0.subscription_ledger import (
    BankApiForbiddenError,
    CashEnvelopeEntry,
    HOUSEHOLD_MEMBERS,
    SubscriptionLedger,
    SubscriptionRecord,
    assert_manual_only_payload,
    build_renewal_alerts,
    compute_household_split,
    detect_bundle_overlaps,
    seed_household_subscriptions,
)


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"plaid_token": "sandbox-123"},
        {"simplefin_url": "https://beta-bridge.simplefin.org/simplefin/accounts"},
        {"routing_number": "021000021"},
        {"account_number": "000123456"},
        {"notes": "https://api.teller.io/accounts"},
        {"notes": "https://openexchangerates.org/api/latest.json"},
        {"access_token": "tok_example"},
        {"api_key": "k_example"},
        {"nested": {"yodlee_id": "abc"}},
    ],
)
def test_assert_manual_only_rejects_bank_api_and_credential_fields(bad_payload: dict) -> None:
    with pytest.raises(BankApiForbiddenError):
        assert_manual_only_payload(bad_payload)


def test_csv_import_blocks_bank_api_columns_and_urls() -> None:
    bad_csv_col = "entry_id,entry_date,envelope,amount_usd,plaid_token\n1,2027-01-01,car_reserve,100,abc\n"
    bad_csv_url = (
        "entry_id,entry_date,envelope,amount_usd,description\n"
        "1,2027-01-01,car_reserve,100,sync from https://api.plaid.com/link\n"
    )
    with SubscriptionLedger() as ledger:
        with pytest.raises(BankApiForbiddenError):
            ledger.import_envelopes_csv(bad_csv_col)
        with pytest.raises(BankApiForbiddenError):
            ledger.import_envelopes_csv(bad_csv_url)


def test_seeded_subscriptions_include_required_cancel_by_dates_and_refund_window() -> None:
    subs = {s.sub_id: s for s in seed_household_subscriptions()}
    assert subs["ps-plus"].cancel_by_date == date(2028, 2, 15)
    assert subs["google-ai-pro-student"].cancel_by_date == date(2027, 6, 1)
    assert subs["youtube-premium"].cancel_by_date == date(2027, 11, 1)
    assert subs["apple-icloud-plus"].refund_window_days == 15
    assert subs["gta-plus"].cancel_by_date == date(2027, 3, 30)


def test_household_split_and_bundle_overlap_detection() -> None:
    subs = seed_household_subscriptions()
    split = compute_household_split(subs)
    assert set(split.keys()) == set(HOUSEHOLD_MEMBERS)
    assert split["Andrew"]["active_count"] == 3.0
    assert split["Dad Greg"]["monthly_usd"] == 2.99
    assert split["nolen.family00@gmail.com"]["monthly_usd"] == 13.99

    overlaps = detect_bundle_overlaps(subs)
    assert any(o["group"] == "gaming_pass" and o["count"] == 2 for o in overlaps)


def test_renewal_alerts_countdown_and_refund_window_deadline() -> None:
    subs = seed_household_subscriptions()
    alerts = build_renewal_alerts(subs, as_of=date(2027, 1, 10), horizon_days=410)
    assert any(a.sub_id == "apple-icloud-plus" and a.alert_type == "renewal_due" and a.urgency == "CRITICAL" for a in alerts)
    assert any(
        a.sub_id == "apple-icloud-plus" and a.alert_type == "refund_window" and a.target_date == "2027-01-30"
        for a in alerts
    )
    assert any(a.sub_id == "gta-plus" and a.alert_type == "cancel_by" and a.days_remaining == 79 for a in alerts)
    assert any(a.sub_id == "ps-plus" and a.alert_type == "cancel_by" and a.target_date == "2028-02-15" for a in alerts)


def test_sqlite_wal_persistence_envelopes_csv_roundtrip_and_warranties(tmp_path: Path) -> None:
    db_file = tmp_path / "manual_ledger.db"
    csv_in = "\n".join(
        [
            "entry_id,entry_date,envelope,amount_usd,description,owner,goal_usd",
            "e1,2027-01-15,fedex_flex_income,250.00,Week 1 shift payout,Andrew,0",
            "e2,2027-01-16,car_reserve,1500.00,Cash reserve deposit,Andrew,10000",
            "e3,2027-01-17,house_move_reserve,2500.00,Wooded ranch reserve,Andrew,25000",
        ]
    )
    with SubscriptionLedger(db_file) as ledger:
        ledger.seed_defaults()
        imported = ledger.import_envelopes_csv(csv_in)
        assert imported == 3
        exported = ledger.export_envelopes_csv()
        assert "fedex_flex_income" in exported
        assert "car_reserve" in exported
        assert "house_move_reserve" in exported

        summary = ledger.envelope_summary()
        assert summary["car_reserve"]["balance_usd"] == 1500.0
        assert summary["car_reserve"]["progress_pct"] == 15.0
        assert summary["house_move_reserve"]["progress_pct"] == 10.0

        report = ledger.build_report(as_of=date(2027, 1, 17))
        assert report["mode"] == "manual_local_only"
        assert report["bank_apis_enabled"] is False
        assert report["external_currency_api"] is False
        assert report["warranty_count"] == 1

    # Re-open to verify SQLite WAL persistence.
    with SubscriptionLedger(db_file) as ledger2:
        assert len(ledger2.list_subscriptions()) == 5
        assert len(ledger2.list_warranties()) == 1


def test_subscription_rejects_invalid_owner_cycle_or_negative_amount() -> None:
    with pytest.raises(ValueError, match="Unknown household member"):
        SubscriptionRecord("x", "Test", "Stranger", "cat", "monthly", 5.0, date(2027, 2, 1))
    with pytest.raises(ValueError, match="Unsupported billing_cycle"):
        SubscriptionRecord("x", "Test", "Andrew", "cat", "decade", 5.0, date(2027, 2, 1))
    with pytest.raises(ValueError, match="negative"):
        SubscriptionRecord("x", "Test", "Andrew", "cat", "monthly", -1.0, date(2027, 2, 1))


def test_envelope_entry_rejects_bank_api_description() -> None:
    with pytest.raises(BankApiForbiddenError):
        CashEnvelopeEntry(
            entry_id="bad",
            entry_date=date(2027, 1, 1),
            envelope="car_reserve",
            amount_usd=50.0,
            description="Auto-pull via simplefin.org",
        )
