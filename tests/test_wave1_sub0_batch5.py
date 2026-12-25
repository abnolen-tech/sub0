"""Wave 1 Batch 5 tests for Sub0 ops, backup freshness, FTS5 safety, versions & circuit breaker."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from sub0.wave1_ops_guards import (
    UpstreamCircuitBreaker,
    check_haos_backup_freshness,
    check_version_baseline,
    detect_unexpected_reboot_event41,
    dry_run_sqlite_restore_verify,
    ingest_nws_storm_webhook,
    plan_govee_room_batch_off,
    sanitize_fts5_query,
    verify_firewall_rule_record,
)


def test_0312_0313_0316_0318_0319():
    assert check_haos_backup_freshness([{"slug": "a", "encrypted": True, "age_days": 2}])["ok"] is True
    assert check_haos_backup_freshness([{"slug": "b", "encrypted": False, "age_days": 1}])["ok"] is False
    assert check_haos_backup_freshness([{"slug": "c", "encrypted": True, "age_days": 9}])["ok"] is False

    ev = detect_unexpected_reboot_event41([{"event_id": 41}, {"event_id": 100}])
    assert ev["detected"] is True and ev["count"] == 1 and ev["alert_priority"] == "P1"

    assert verify_firewall_rule_record(["CommandCenter-8788-LAN-Tailscale"])["ok"] is True
    assert verify_firewall_rule_record(["OtherRule"])["ok"] is False

    wx = ingest_nws_storm_webhook({"event": "Tornado Warning", "area": "Five Forks"})
    assert wx["accepted"] is True and wx["storm_mode"] is True and wx["priority"] == "P0"

    batch = plan_govee_room_batch_off(
        "office",
        [
            {"id": "g1", "room": "Office", "name": "Desk Lamp"},
            {"id": "pc1", "room": "Office", "name": "PC Smart Plug Pro"},
            {"id": "g2", "room": "Bedroom", "name": "Bed Lamp"},
        ],
        protected_ids=frozenset({"pc1"}),
    )
    assert batch["turn_off_ids"] == ["g1"]
    assert batch["excluded_ids"] == ["pc1"]


def test_0321_0322_0323_0353(tmp_path: Path):
    q = sanitize_fts5_query('hello NEAR/2 "world" NOT (bad*)')
    assert "NEAR" not in q and "NOT" not in q and "(" not in q and "*" not in q
    assert '"hello"' in q and '"world"' in q

    ver_ok = check_version_baseline(ha_version="2026.12.2", tailscale_version="1.106.5")
    assert ver_ok["ok"] is True
    ver_old = check_version_baseline(ha_version="2026.11.0", tailscale_version="1.106.5")
    assert ver_old["ok"] is False

    db = tmp_path / "snap.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x TEXT);")
    conn.execute("INSERT INTO t (x) VALUES ('ok');")
    conn.commit()
    conn.close()
    res = dry_run_sqlite_restore_verify(str(db))
    assert res == {"ok": True, "integrity_check": "ok"}

    clock = [10.0]
    cb = UpstreamCircuitBreaker(failure_threshold=3, open_sec=30.0, now_fn=lambda: clock[0])
    assert cb.call(lambda: {"ha": "ok"}) == ({"ha": "ok"}, "live")

    def _boom():
        raise TimeoutError("haos rebooting")

    for _ in range(3):
        val, src = cb.call(_boom)
        assert val == {"ha": "ok"} and src == "fallback_cached"
    assert cb.call(lambda: {"ha": "new"}) == ({"ha": "ok"}, "circuit_open_cached")
    clock[0] = 41.0
    assert cb.call(lambda: {"ha": "recovered"}) == ({"ha": "recovered"}, "live")
