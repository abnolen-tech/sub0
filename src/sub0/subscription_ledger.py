"""Wallos-Style Zero-Bank-API Subscription, Cash-Envelope & Warranty Ledger.

Wave 5 Phase W5-9 (Epics 49-54). Pure Python stdlib (SQLite WAL + JSON + CSV).
Security invariants:
  - Strictly manual local JSON/CSV/SQLite only.
  - Zero bank-linking APIs (blocks Plaid, SimpleFIN, Yodlee, Finicity, MX, Teller).
  - Zero external currency conversion or AI API URLs.
  - Zero credential, routing-number, account-number, or token fields allowed.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping

HOUSEHOLD_MEMBERS: tuple[str, ...] = ("Andrew", "Dad Greg", "nolen.family00@gmail.com")

BILLING_CYCLES_PER_YEAR: dict[str, float] = {
    "weekly": 52.0,
    "biweekly": 26.0,
    "monthly": 12.0,
    "quarterly": 4.0,
    "semiannual": 2.0,
    "annual": 1.0,
    "yearly": 1.0,
}

_FORBIDDEN_KEY_RE = re.compile(
    r"(plaid|simplefin|yodlee|finicity|mx_token|teller|bank_api|link_token|access_token|"
    r"public_token|client_secret|api_key|routing_number|account_number|iban|swift_bic|"
    r"oauth_token|bearer|fx_api|currency_api|openexchange|fixer_key)",
    re.IGNORECASE,
)
_FORBIDDEN_VALUE_RE = re.compile(
    r"(plaid\.com|simplefin\.org|beta-bridge\.simplefin|yodlee\.com|finicity\.com|"
    r"api\.mx\.com|api\.teller\.io|openexchangerates\.org|api\.fixer\.io|"
    r"api\.exchangerate|api\.openai\.com|api\.anthropic\.com)",
    re.IGNORECASE,
)


class BankApiForbiddenError(ValueError):
    """Raised whenever any bank-API URL, external FX/AI URL, or credential field appears."""


def assert_manual_only_payload(payload: Mapping[str, Any] | str) -> None:
    """Reject any bank-linking URL, external FX/AI endpoint, or credential field."""
    if isinstance(payload, str):
        if _FORBIDDEN_VALUE_RE.search(payload):
            raise BankApiForbiddenError(f"Blocked external bank/FX/AI endpoint in manual ledger input: {payload!r}")
        if _FORBIDDEN_KEY_RE.search(payload):
            raise BankApiForbiddenError(f"Blocked credential or bank-API token keyword in input: {payload!r}")
        return

    for key, val in payload.items():
        key_s = str(key)
        if _FORBIDDEN_KEY_RE.search(key_s):
            raise BankApiForbiddenError(f"Blocked bank-API or credential field {key_s!r} in manual ledger.")
        if isinstance(val, Mapping):
            assert_manual_only_payload(val)
        elif isinstance(val, (list, tuple)):
            for item in val:
                if isinstance(item, Mapping):
                    assert_manual_only_payload(item)
                elif isinstance(item, str) and _FORBIDDEN_VALUE_RE.search(item):
                    raise BankApiForbiddenError(f"Blocked external bank/FX/AI URL in field {key_s!r}.")
        elif isinstance(val, str):
            if _FORBIDDEN_VALUE_RE.search(val):
                raise BankApiForbiddenError(f"Blocked external bank/FX/AI URL in field {key_s!r}: {val!r}")


@dataclass(frozen=True)
class SubscriptionRecord:
    """Manual household subscription record."""

    sub_id: str
    name: str
    owner: str
    category: str
    billing_cycle: str
    amount_usd: float
    next_renewal_date: date
    cancel_by_date: date | None = None
    refund_window_days: int = 0
    bundle_group: str = ""
    active: bool = True
    notes: str = ""

    def __post_init__(self) -> None:
        if self.owner not in HOUSEHOLD_MEMBERS:
            raise ValueError(f"Unknown household member {self.owner!r}; allowed: {HOUSEHOLD_MEMBERS}.")
        if self.billing_cycle.lower() not in BILLING_CYCLES_PER_YEAR:
            raise ValueError(f"Unsupported billing_cycle {self.billing_cycle!r}.")
        if float(self.amount_usd) < 0:
            raise ValueError("amount_usd cannot be negative.")
        if self.refund_window_days < 0:
            raise ValueError("refund_window_days cannot be negative.")
        assert_manual_only_payload({"name": self.name, "notes": self.notes, "category": self.category})

    @property
    def annual_cost_usd(self) -> float:
        factor = BILLING_CYCLES_PER_YEAR[self.billing_cycle.lower()]
        return round(float(self.amount_usd) * factor, 2)

    @property
    def monthly_equivalent_usd(self) -> float:
        return round(self.annual_cost_usd / 12.0, 2)


@dataclass(frozen=True)
class CashEnvelopeEntry:
    """Offline manual cash-envelope transaction (income, reserve deposit, or spend)."""

    entry_id: str
    entry_date: date
    envelope: str  # e.g., "fedex_flex_income", "car_reserve", "house_move_reserve"
    amount_usd: float
    description: str
    owner: str = "Andrew"
    goal_usd: float = 0.0

    def __post_init__(self) -> None:
        if self.owner not in HOUSEHOLD_MEMBERS:
            raise ValueError(f"Unknown household member {self.owner!r}.")
        assert_manual_only_payload({"envelope": self.envelope, "description": self.description})


@dataclass(frozen=True)
class WarrantyRecord:
    """Local household warranty & purchase receipt tracker."""

    warranty_id: str
    item_name: str
    purchase_date: date
    expiration_date: date
    vendor: str
    coverage_notes: str = ""

    def __post_init__(self) -> None:
        assert_manual_only_payload(
            {"item_name": self.item_name, "vendor": self.vendor, "coverage_notes": self.coverage_notes}
        )


@dataclass(frozen=True)
class RenewalAlert:
    """Upcoming renewal, cancel-by, or refund-window alert."""

    sub_id: str
    name: str
    owner: str
    alert_type: str  # "cancel_by" | "renewal_due" | "refund_window"
    target_date: str
    days_remaining: int
    amount_usd: float
    urgency: str  # "CRITICAL" | "HIGH" | "MEDIUM" | "INFO"
    message: str


def seed_household_subscriptions() -> list[SubscriptionRecord]:
    """Deterministic manual baseline for household subscriptions and cancel-by dates."""
    return [
        SubscriptionRecord(
            sub_id="ps-plus",
            name="PlayStation Plus",
            owner="Andrew",
            category="gaming",
            billing_cycle="annual",
            amount_usd=79.99,
            next_renewal_date=date(2028, 2, 15),
            cancel_by_date=date(2028, 2, 15),
            bundle_group="gaming_pass",
            notes="Cancel-by reminder set for 2028-02-15 before auto-renew.",
        ),
        SubscriptionRecord(
            sub_id="google-ai-pro-student",
            name="Google AI Pro (Student Promo)",
            owner="Andrew",
            category="ai_productivity",
            billing_cycle="monthly",
            amount_usd=0.0,
            next_renewal_date=date(2027, 6, 15),
            cancel_by_date=date(2027, 6, 1),
            bundle_group="google_cloud_ai",
            notes="Student promo ends June 2027; verify cancel-by before billing converts.",
        ),
        SubscriptionRecord(
            sub_id="youtube-premium",
            name="YouTube Premium",
            owner="nolen.family00@gmail.com",
            category="media_streaming",
            billing_cycle="monthly",
            amount_usd=13.99,
            next_renewal_date=date(2027, 11, 15),
            cancel_by_date=date(2027, 11, 1),
            bundle_group="google_media",
            notes="Review renewal in November 2027.",
        ),
        SubscriptionRecord(
            sub_id="apple-icloud-plus",
            name="Apple iCloud+",
            owner="Dad Greg",
            category="cloud_storage",
            billing_cycle="monthly",
            amount_usd=2.99,
            next_renewal_date=date(2027, 1, 15),
            refund_window_days=15,
            bundle_group="cloud_backup",
            notes="15-day refund window policy applies after renewal charge.",
        ),
        SubscriptionRecord(
            sub_id="gta-plus",
            name="GTA+",
            owner="Andrew",
            category="gaming",
            billing_cycle="monthly",
            amount_usd=7.99,
            next_renewal_date=date(2027, 3, 30),
            cancel_by_date=date(2027, 3, 30),
            bundle_group="gaming_pass",
            notes="Cancel-by reminder on 2027-03-30.",
        ),
    ]


def seed_household_warranties() -> list[WarrantyRecord]:
    """Seed baseline household warranties (offline local only)."""
    return [
        WarrantyRecord(
            warranty_id="ao-smith-wh-2025",
            item_name="A.O. Smith Signature 100 Water Heater",
            purchase_date=date(2025, 9, 18),
            expiration_date=date(2031, 9, 18),
            vendor="Local Installation",
            coverage_notes="6-year limited tank warranty reference from 2025-09-18 install.",
        )
    ]


def _classify_urgency(days_remaining: int) -> str:
    if days_remaining <= 7:
        return "CRITICAL"
    if days_remaining <= 30:
        return "HIGH"
    if days_remaining <= 90:
        return "MEDIUM"
    return "INFO"


def detect_bundle_overlaps(subscriptions: Iterable[SubscriptionRecord]) -> list[dict[str, Any]]:
    """Flag overlapping active subscriptions sharing the same category or bundle_group."""
    by_group: dict[str, list[SubscriptionRecord]] = {}
    for sub in subscriptions:
        if not sub.active:
            continue
        key = sub.bundle_group.strip() or sub.category.strip()
        by_group.setdefault(key, []).append(sub)
    overlaps: list[dict[str, Any]] = []
    for key, subs in sorted(by_group.items()):
        if len(subs) >= 2:
            overlaps.append(
                {
                    "group": key,
                    "count": len(subs),
                    "subscriptions": [s.sub_id for s in subs],
                    "combined_monthly_usd": round(sum(s.monthly_equivalent_usd for s in subs), 2),
                }
            )
    return overlaps


def compute_household_split(subscriptions: Iterable[SubscriptionRecord]) -> dict[str, dict[str, float]]:
    """Calculate monthly-equivalent and annual cost per household member."""
    totals: dict[str, dict[str, float]] = {
        m: {"monthly_usd": 0.0, "annual_usd": 0.0, "active_count": 0.0} for m in HOUSEHOLD_MEMBERS
    }
    for sub in subscriptions:
        if not sub.active:
            continue
        bucket = totals.setdefault(sub.owner, {"monthly_usd": 0.0, "annual_usd": 0.0, "active_count": 0.0})
        bucket["monthly_usd"] = round(bucket["monthly_usd"] + sub.monthly_equivalent_usd, 2)
        bucket["annual_usd"] = round(bucket["annual_usd"] + sub.annual_cost_usd, 2)
        bucket["active_count"] += 1.0
    return totals


def build_renewal_alerts(
    subscriptions: Iterable[SubscriptionRecord],
    *,
    as_of: date,
    horizon_days: int = 365,
) -> list[RenewalAlert]:
    """Generate renewal countdown, cancel-by, and refund-window alerts."""
    alerts: list[RenewalAlert] = []
    for sub in subscriptions:
        if not sub.active:
            continue
        if sub.cancel_by_date is not None:
            delta = (sub.cancel_by_date - as_of).days
            if -1 <= delta <= horizon_days:
                alerts.append(
                    RenewalAlert(
                        sub_id=sub.sub_id,
                        name=sub.name,
                        owner=sub.owner,
                        alert_type="cancel_by",
                        target_date=sub.cancel_by_date.isoformat(),
                        days_remaining=delta,
                        amount_usd=sub.amount_usd,
                        urgency=_classify_urgency(delta),
                        message=f"{sub.name} cancel-by date {sub.cancel_by_date.isoformat()} ({delta} days).",
                    )
                )
        r_delta = (sub.next_renewal_date - as_of).days
        if -1 <= r_delta <= horizon_days:
            alerts.append(
                RenewalAlert(
                    sub_id=sub.sub_id,
                    name=sub.name,
                    owner=sub.owner,
                    alert_type="renewal_due",
                    target_date=sub.next_renewal_date.isoformat(),
                    days_remaining=r_delta,
                    amount_usd=sub.amount_usd,
                    urgency=_classify_urgency(r_delta),
                    message=f"{sub.name} renews {sub.next_renewal_date.isoformat()} (${sub.amount_usd:.2f}).",
                )
            )
        if sub.refund_window_days > 0:
            refund_deadline = sub.next_renewal_date + timedelta(days=sub.refund_window_days)
            rf_delta = (refund_deadline - as_of).days
            if 0 <= rf_delta <= horizon_days:
                alerts.append(
                    RenewalAlert(
                        sub_id=sub.sub_id,
                        name=sub.name,
                        owner=sub.owner,
                        alert_type="refund_window",
                        target_date=refund_deadline.isoformat(),
                        days_remaining=rf_delta,
                        amount_usd=sub.amount_usd,
                        urgency=_classify_urgency(rf_delta),
                        message=(
                            f"{sub.name} {sub.refund_window_days}-day refund window ends "
                            f"{refund_deadline.isoformat()}."
                        ),
                    )
                )
    alerts.sort(key=lambda a: (a.days_remaining, a.sub_id, a.alert_type))
    return alerts


class SubscriptionLedger:
    """Manual local SQLite WAL ledger for subscriptions, cash envelopes, and warranties."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        stmts = [
            """CREATE TABLE IF NOT EXISTS subscriptions (
                sub_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                owner TEXT NOT NULL,
                category TEXT NOT NULL,
                billing_cycle TEXT NOT NULL,
                amount_usd REAL NOT NULL,
                next_renewal_date TEXT NOT NULL,
                cancel_by_date TEXT,
                refund_window_days INTEGER NOT NULL DEFAULT 0,
                bundle_group TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                notes TEXT NOT NULL DEFAULT ''
            )""",
            """CREATE TABLE IF NOT EXISTS cash_envelopes (
                entry_id TEXT PRIMARY KEY,
                entry_date TEXT NOT NULL,
                envelope TEXT NOT NULL,
                amount_usd REAL NOT NULL,
                description TEXT NOT NULL,
                owner TEXT NOT NULL,
                goal_usd REAL NOT NULL DEFAULT 0.0
            )""",
            """CREATE TABLE IF NOT EXISTS warranties (
                warranty_id TEXT PRIMARY KEY,
                item_name TEXT NOT NULL,
                purchase_date TEXT NOT NULL,
                expiration_date TEXT NOT NULL,
                vendor TEXT NOT NULL,
                coverage_notes TEXT NOT NULL DEFAULT ''
            )""",
        ]
        for s in stmts:
            self._conn.execute(s)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SubscriptionLedger":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def upsert_subscription(self, sub: SubscriptionRecord) -> None:
        self._conn.execute(
            """INSERT INTO subscriptions (
                sub_id, name, owner, category, billing_cycle, amount_usd,
                next_renewal_date, cancel_by_date, refund_window_days,
                bundle_group, active, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(sub_id) DO UPDATE SET
                name=excluded.name,
                owner=excluded.owner,
                category=excluded.category,
                billing_cycle=excluded.billing_cycle,
                amount_usd=excluded.amount_usd,
                next_renewal_date=excluded.next_renewal_date,
                cancel_by_date=excluded.cancel_by_date,
                refund_window_days=excluded.refund_window_days,
                bundle_group=excluded.bundle_group,
                active=excluded.active,
                notes=excluded.notes""",
            (
                sub.sub_id,
                sub.name,
                sub.owner,
                sub.category,
                sub.billing_cycle,
                sub.amount_usd,
                sub.next_renewal_date.isoformat(),
                sub.cancel_by_date.isoformat() if sub.cancel_by_date else None,
                sub.refund_window_days,
                sub.bundle_group,
                1 if sub.active else 0,
                sub.notes,
            ),
        )
        self._conn.commit()

    def list_subscriptions(self) -> list[SubscriptionRecord]:
        rows = self._conn.execute("SELECT * FROM subscriptions ORDER BY next_renewal_date, sub_id").fetchall()
        return [
            SubscriptionRecord(
                sub_id=r["sub_id"],
                name=r["name"],
                owner=r["owner"],
                category=r["category"],
                billing_cycle=r["billing_cycle"],
                amount_usd=float(r["amount_usd"]),
                next_renewal_date=date.fromisoformat(r["next_renewal_date"]),
                cancel_by_date=date.fromisoformat(r["cancel_by_date"]) if r["cancel_by_date"] else None,
                refund_window_days=int(r["refund_window_days"]),
                bundle_group=r["bundle_group"],
                active=bool(r["active"]),
                notes=r["notes"],
            )
            for r in rows
        ]

    def add_envelope_entry(self, entry: CashEnvelopeEntry) -> None:
        self._conn.execute(
            """INSERT INTO cash_envelopes (entry_id, entry_date, envelope, amount_usd, description, owner, goal_usd)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(entry_id) DO UPDATE SET
                   entry_date=excluded.entry_date,
                   envelope=excluded.envelope,
                   amount_usd=excluded.amount_usd,
                   description=excluded.description,
                   owner=excluded.owner,
                   goal_usd=excluded.goal_usd""",
            (
                entry.entry_id,
                entry.entry_date.isoformat(),
                entry.envelope,
                entry.amount_usd,
                entry.description,
                entry.owner,
                entry.goal_usd,
            ),
        )
        self._conn.commit()

    def import_envelopes_csv(self, csv_text: str) -> int:
        """Import manual cash-envelope CSV rows, blocking any bank-API or credential fields."""
        reader = csv.DictReader(io.StringIO(csv_text.strip()))
        if not reader.fieldnames:
            return 0
        for col in reader.fieldnames:
            if _FORBIDDEN_KEY_RE.search(col or ""):
                raise BankApiForbiddenError(f"Blocked CSV column {col!r} in manual cash-envelope import.")
        count = 0
        for idx, row in enumerate(reader, start=1):
            assert_manual_only_payload(row)
            entry = CashEnvelopeEntry(
                entry_id=(row.get("entry_id") or f"csv-{idx}").strip(),
                entry_date=date.fromisoformat(row["entry_date"].strip()),
                envelope=row["envelope"].strip(),
                amount_usd=float(row["amount_usd"]),
                description=(row.get("description") or "").strip(),
                owner=(row.get("owner") or "Andrew").strip(),
                goal_usd=float(row.get("goal_usd") or 0.0),
            )
            self.add_envelope_entry(entry)
            count += 1
        return count

    def export_envelopes_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(["entry_id", "entry_date", "envelope", "amount_usd", "description", "owner", "goal_usd"])
        rows = self._conn.execute("SELECT * FROM cash_envelopes ORDER BY entry_date, entry_id").fetchall()
        for r in rows:
            writer.writerow(
                [r["entry_id"], r["entry_date"], r["envelope"], r["amount_usd"], r["description"], r["owner"], r["goal_usd"]]
            )
        return buf.getvalue()

    def envelope_summary(self) -> dict[str, dict[str, float]]:
        rows = self._conn.execute("SELECT envelope, amount_usd, goal_usd FROM cash_envelopes").fetchall()
        out: dict[str, dict[str, float]] = {}
        for r in rows:
            env = r["envelope"]
            bucket = out.setdefault(env, {"balance_usd": 0.0, "goal_usd": 0.0, "progress_pct": 0.0, "entries": 0.0})
            bucket["balance_usd"] = round(bucket["balance_usd"] + float(r["amount_usd"]), 2)
            bucket["goal_usd"] = max(bucket["goal_usd"], float(r["goal_usd"]))
            bucket["entries"] += 1.0
        for bucket in out.values():
            if bucket["goal_usd"] > 0:
                bucket["progress_pct"] = round(min(100.0, (bucket["balance_usd"] / bucket["goal_usd"]) * 100.0), 2)
        return out

    def upsert_warranty(self, rec: WarrantyRecord) -> None:
        self._conn.execute(
            """INSERT INTO warranties (warranty_id, item_name, purchase_date, expiration_date, vendor, coverage_notes)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(warranty_id) DO UPDATE SET
                   item_name=excluded.item_name,
                   purchase_date=excluded.purchase_date,
                   expiration_date=excluded.expiration_date,
                   vendor=excluded.vendor,
                   coverage_notes=excluded.coverage_notes""",
            (
                rec.warranty_id,
                rec.item_name,
                rec.purchase_date.isoformat(),
                rec.expiration_date.isoformat(),
                rec.vendor,
                rec.coverage_notes,
            ),
        )
        self._conn.commit()

    def list_warranties(self) -> list[WarrantyRecord]:
        rows = self._conn.execute("SELECT * FROM warranties ORDER BY expiration_date, warranty_id").fetchall()
        return [
            WarrantyRecord(
                warranty_id=r["warranty_id"],
                item_name=r["item_name"],
                purchase_date=date.fromisoformat(r["purchase_date"]),
                expiration_date=date.fromisoformat(r["expiration_date"]),
                vendor=r["vendor"],
                coverage_notes=r["coverage_notes"],
            )
            for r in rows
        ]

    def seed_defaults(self) -> None:
        for sub in seed_household_subscriptions():
            self.upsert_subscription(sub)
        for war in seed_household_warranties():
            self.upsert_warranty(war)

    def build_report(self, *, as_of: date, horizon_days: int = 365) -> dict[str, Any]:
        subs = self.list_subscriptions()
        alerts = build_renewal_alerts(subs, as_of=as_of, horizon_days=horizon_days)
        return {
            "mode": "manual_local_only",
            "bank_apis_enabled": False,
            "external_currency_api": False,
            "as_of": as_of.isoformat(),
            "subscription_count": len(subs),
            "household_split": compute_household_split(subs),
            "bundle_overlaps": detect_bundle_overlaps(subs),
            "alerts": [asdict(a) for a in alerts],
            "envelopes": self.envelope_summary(),
            "warranty_count": len(self.list_warranties()),
        }

    def export_json(self, *, as_of: date) -> str:
        return json.dumps(self.build_report(as_of=as_of), indent=2)
