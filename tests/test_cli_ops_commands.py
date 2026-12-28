"""Tests for --pc2-blueprint and --macros-list CLI ops commands (FEAT-023)."""

from __future__ import annotations

import json

from sub0.cli import main


def test_cli_pc2_blueprint_json(capsys):
    rc = main(["--pc2-blueprint", "dual_amd", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_pc2_blueprint_v1"
    assert data["gpu_mode"] == "dual_amd"
    assert "/dev/dri:/dev/dri" in data["docker_compose_yaml"]


def test_cli_macros_list_json(capsys):
    rc = main(["--macros-list", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] >= 7
    ids = {m["preset_id"] for m in data["macros"]}
    assert {"storm_prep", "goodnight_house", "gaming_load"}.issubset(ids)


def test_cli_haos_preflight_json(capsys):
    rc = main(["--haos-preflight", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["packages_verified"] == 6
    assert data["errors"] == []


def test_cli_tundra_summary_json(capsys):
    rc = main(["--tundra-summary", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert "private_sale_packet" in data
    assert data["private_sale_packet"]["no_trade_in"] is True
    assert "analytics" in data


def test_cli_fleet_matrix_json(capsys):
    rc = main(["--fleet-matrix", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert "nodes" in data
    assert len(data["nodes"]) >= 5
    assert "online_count" in data
    assert "live_target_count" in data


def test_cli_full_audit_json(capsys):
    rc = main(["--full-audit", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_full_audit_v1"
    assert data["ok"] is True
    assert data["macros_count"] >= 7
    assert data["tundra"]["no_trade_in"] is True


def test_cli_pc2_hardening_check_json(capsys):
    rc = main(["--pc2-hardening-check", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_pc2_hardening_v1"
    assert data["ok"] is True
    assert data["passed_count"] == data["total_count"]
    assert data["checks"]["no_new_privileges"] is True
    assert data["checks"]["loopback_healthcheck"] is True
    assert data["checks"]["tailscale_ssh"] is True


def test_cli_ev_charge_plan_json(capsys):
    rc = main(["--ev-charge-plan", "--daily-miles", "40", "--charger-kw", "7.2", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_ev_charge_plan_v1"
    assert data["dry_run"] is True
    assert data["fits_lec_off_peak_8h_window"] is True
    assert data["annual_savings_vs_tundra_16mpg_usd"] > 1500.0


def test_cli_tundra_inspection_json(capsys):
    rc = main(["--tundra-inspection", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_tundra_inspection_v1"
    assert data["no_trade_in"] is True
    assert data["total_count"] == 8
    assert data["failed_count"] == 0
    assert data["ready_for_trip_or_sale"] is True


def test_cli_borgmatic_check_json(capsys):
    rc = main(["--borgmatic-check", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_borgmatic_check_v1"
    assert data["ok"] is True
    assert data["passed_count"] == data["total_count"]
    assert data["checks"]["systemd_persistent"] is True


def test_cli_suite_scorecard_json(capsys):
    rc = main(["--suite-scorecard", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_scorecard_v1"
    assert data["ok"] is True
    assert data["score"] == 5
    assert data["spend_usd"] == 0.0


def test_cli_road_trip_plan_json(capsys):
    rc = main(["--road-trip-plan", "--trip-miles", "420", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_road_trip_v1"
    assert data["dry_run"] is True
    assert data["dcfc_stops"] >= 1
    assert data["ev_savings_usd"] > 35.0


def test_cli_tailscale_gro_check_json(capsys):
    rc = main(["--tailscale-gro-check", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_tailscale_gro_v1"
    assert data["ok"] is True
    assert data["passed_count"] == data["total_count"]


def test_cli_daily_brief_json(capsys):
    rc = main(["--daily-brief", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_daily_brief_v1"
    assert data["ok"] is True
    assert data["pc2_udp_gro_ready"] is True
    assert data["tundra_recall_watch"] == "26V748"


def test_cli_rf_channel_check_clean_and_conflict(capsys):
    rc_ok = main(["--rf-channel-check", "--wifi-ch", "1", "--zigbee-ch", "20", "--thread-ch", "25", "--json"])
    assert rc_ok == 0
    d_ok = json.loads(capsys.readouterr().out)
    assert d_ok["ok"] is True
    assert d_ok["conflicts"] == []

    rc_bad = main(["--rf-channel-check", "--wifi-ch", "1", "--zigbee-ch", "11", "--thread-ch", "11", "--json"])
    assert rc_bad == 1
    d_bad = json.loads(capsys.readouterr().out)
    assert d_bad["ok"] is False
    assert len(d_bad["conflicts"]) >= 2


def test_cli_nvme_smart_check_json(capsys):
    rc = main(["--nvme-smart-check", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_nvme_smart_check_v1"
    assert data["ok"] is True
    assert data["passed_count"] == data["total_count"]


def test_cli_depreciation_calc_json(capsys):
    rc = main(["--depreciation-calc", "--purchase-usd", "18500", "--current-usd", "14500", "--years-owned", "8", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_depreciation_calc_v1"
    assert data["dry_run"] is True
    assert data["net_depreciation_usd"] == 4000.0
    assert data["true_cost_per_day_usd"] > 0.0


def test_cli_nws_alert_route_json(capsys):
    rc = main(["--nws-alert-route", "--nws-severity", "Extreme", "--nws-event", "Tornado Warning", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_nws_alert_route_v1"
    assert data["bypass_android_dnd"] is True
    assert data["android_channel"] == "alarm_stream"
    assert data["locks_read_only_enforced"] is True


def test_cli_diun_policy_check_json(capsys):
    rc = main(["--diun-policy-check", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_diun_policy_v1"
    assert data["ok"] is True
    assert data["passed_count"] == data["total_count"]


def test_cli_appliance_state_json(capsys):
    rc = main(["--appliance-state", "--watts", "2.0", "--below-sec", "130", "--prev-state", "running", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_appliance_state_v1"
    assert data["next_state"] == "done"
    assert data["notify_cycle_done"] is True
    assert data["pc_plugs_excluded"] is True


def test_cli_freeze_leak_eval_json(capsys):
    rc = main(["--freeze-leak-eval", "--temp-f", "32", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_freeze_leak_v1"
    assert data["severity"] == "CRITICAL_FREEZE"
    assert data["bypass_android_dnd"] is True
    assert data["recommend_slow_drip"] is True


def test_cli_occupancy_eval_guest_and_away(capsys):
    rc1 = main(["--occupancy-eval", "--residents-home", "0", "--guest-mode", "--away-min", "30", "--json"])
    assert rc1 == 0
    d1 = json.loads(capsys.readouterr().out)
    assert d1["mode"] == "GUEST_HOLD"
    assert d1["allow_away_routines"] is False

    rc2 = main(["--occupancy-eval", "--residents-home", "0", "--away-min", "20", "--json"])
    assert rc2 == 0
    d2 = json.loads(capsys.readouterr().out)
    assert d2["mode"] == "AWAY_CONFIRMED"
    assert d2["allow_away_routines"] is True


def test_cli_ssh_ufw_check_json(capsys):
    rc = main(["--ssh-ufw-check", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_ssh_ufw_check_v1"
    assert data["ok"] is True
    assert data["passed_count"] == 4
    assert data["total_count"] == 4
    assert data["tailscale_only_ingress"] is True


def test_cli_logcap_check_json(capsys):
    rc = main(["--logcap-check", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_logcap_check_v1"
    assert data["ok"] is True
    assert data["passed_count"] == 4
    assert data["total_count"] == 4
    assert data["nvme_bloat_protected"] is True


def test_cli_zram_check_json(capsys):
    rc = main(["--zram-check", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_zram_check_v1"
    assert data["ok"] is True
    assert data["passed_count"] == 4
    assert data["total_count"] == 4
    assert data["nvme_tbw_protected"] is True


def test_cli_peak_cool_eval_json(capsys):
    rc1 = main(["--peak-cool-eval", "--hour", "13", "--forecast-f", "96", "--json"])
    assert rc1 == 0
    d1 = json.loads(capsys.readouterr().out)
    assert d1["phase"] == "PRE_COOL"
    assert d1["target_cool_f"] == 66

    rc2 = main(["--peak-cool-eval", "--hour", "16", "--forecast-f", "92", "--json"])
    assert rc2 == 0
    d2 = json.loads(capsys.readouterr().out)
    assert d2["phase"] == "PEAK_COAST"
    assert d2["ceiling_fan_boost"] is True


def test_cli_mold_fan_eval_json(capsys):
    rc1 = main(["--mold-fan-eval", "--rise-pct", "1.8", "--fan-min", "5", "--json"])
    assert rc1 == 0
    d1 = json.loads(capsys.readouterr().out)
    assert d1["action"] == "SHOWER_VENT"
    assert d1["fan_on"] is True

    rc2 = main(["--mold-fan-eval", "--rise-pct", "0.1", "--fan-min", "95", "--json"])
    assert rc2 == 0
    d2 = json.loads(capsys.readouterr().out)
    assert d2["action"] == "FAILSAFE_90M_CUTOFF"
    assert d2["alert_stuck_fan"] is True


def test_cli_docker_daemon_check_json(capsys):
    rc = main(["--docker-daemon-check", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_docker_daemon_v1"
    assert data["ok"] is True
    assert data["passed_count"] == 4


def test_cli_milestone_200_json(capsys):
    rc = main(["--milestone-200", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "zero_suite_milestone_200_v1"
    assert data["milestone"] == 200
    assert data["ok"] is True
    assert data["passed_count"] == 5
    assert data["spend_usd"] == 0.0


















