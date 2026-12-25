"""Unit & security tests for Sub0 Wave 0 hardening batch.

Covers Wave 0 IDs: 0108, 0117, 0170, 0182, 0263, 0264, 0265, 0266, 0267,
0268, 0269, 0314, 0317, 0320, 0398, 0399.
"""

from __future__ import annotations

import ast
import importlib.metadata
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from sub0.credman import get_sub0_secret
from sub0.safety_guards import (
    PendingShutdownController,
    ShutdownCooldownGate,
    evaluate_ups_shutdown,
    is_wallbox_ocpp_enabled,
    require_explicit_live_opt_in,
)
from sub0.security_audit_log import SecurityAuditLog
from sub0.settings import Sub0StrictSettings

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src" / "sub0"


def test_0108_strict_settings_fail_fast() -> None:
    cfg = Sub0StrictSettings()
    assert cfg.allow_remote_paid is False
    assert cfg.wallbox_ocpp_enabled is False
    with pytest.raises(ValidationError):
        Sub0StrictSettings(allow_remote_paid=True)
    with pytest.raises(ValidationError):
        Sub0StrictSettings(qwen4_api_base="https://api.openai.com/v1")
    with pytest.raises(ValidationError):
        Sub0StrictSettings(unexpected_key="boom")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        Sub0StrictSettings(pc_shutdown_cooldown_sec="300")  # type: ignore[arg-type]


def test_0117_security_audit_log_records_only_401_403_409(tmp_path: Path) -> None:
    audit = SecurityAuditLog(tmp_path / "audit.db")
    assert audit.record_blocked(status_code=200, route="/ok") is False
    assert audit.record_blocked(status_code=401, route="/api/x", reason="Bearer secret-token-12345") is True
    assert audit.record_blocked(status_code=403, route="/locks/1/unlock", reason="read_only") is True
    assert audit.record_blocked(status_code=409, route="/pc/plug-off", reason="lhm_online") is True
    rows = audit.list_recent()
    assert [r["status_code"] for r in rows] == [409, 403, 401]
    assert "secret-token-12345" not in rows[2]["reason"]
    assert "[REDACTED]" in rows[2]["reason"]


def test_0170_credman_fallback() -> None:
    assert get_sub0_secret("K", env={"K": "e"}, cred_reader=lambda _t: "c") == ("c", "credman")
    assert get_sub0_secret("K", env={"K": "e"}, cred_reader=lambda _t: None) == ("e", "env")
    assert get_sub0_secret("K", env={}, cred_reader=lambda _t: None) == (None, "missing")


def test_0182_ups_low_battery_trigger() -> None:
    assert evaluate_ups_shutdown(18, on_battery=True)["trigger"] is True
    assert evaluate_ups_shutdown(18, on_battery=True)["dry_run"] is True
    assert evaluate_ups_shutdown(18, on_battery=False)["trigger"] is False
    assert evaluate_ups_shutdown(80, on_battery=True)["trigger"] is False
    assert evaluate_ups_shutdown(None, on_battery=True)["trigger"] is False


def test_0263_0265_0317_no_pickle_yaml_insecure_tls_or_paid_endpoints() -> None:
    paid_hosts = ("api.openai.com", "api.anthropic.com", "api.cohere.ai", "api.perplexity.ai")
    for py_file in sorted(SRC_DIR.glob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "pickle", py_file.name
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] != "pickle", py_file.name
        assert not re.search(r"\byaml\.load\s*\(", text), py_file.name
        assert "verify=False" not in text, py_file.name
        assert "_create_unverified_context" not in text, py_file.name
        for host in paid_hosts:
            assert host not in text, f"Paid endpoint {host} in {py_file.name}"


def test_0266_wallbox_ocpp_dormant_by_default() -> None:
    assert is_wallbox_ocpp_enabled() is False
    assert is_wallbox_ocpp_enabled(None) is False
    assert is_wallbox_ocpp_enabled(False) is False
    assert is_wallbox_ocpp_enabled(True) is True
    assert not list(REPO_ROOT.rglob("wallbox_ocpp_server.py"))


def test_0267_explicit_dry_run_false_required() -> None:
    with pytest.raises(PermissionError):
        require_explicit_live_opt_in()
    with pytest.raises(PermissionError):
        require_explicit_live_opt_in(dry_run=True)
    require_explicit_live_opt_in(dry_run=False)


def test_0268_shutdown_cooldown_one_per_five_min() -> None:
    clock = {"t": 100.0}
    gate = ShutdownCooldownGate(cooldown_sec=300.0, now_fn=lambda: clock["t"])
    assert gate.try_acquire() == (True, 0.0)
    clock["t"] = 250.0
    ok, wait_s = gate.try_acquire()
    assert ok is False and wait_s == 150.0
    clock["t"] = 400.0
    assert gate.try_acquire() == (True, 0.0)


def test_0314_graceful_cancel_within_15s() -> None:
    clock = {"t": 10.0}
    ctrl = PendingShutdownController(grace_sec=15.0, now_fn=lambda: clock["t"])
    ctrl.request_shutdown()
    clock["t"] = 20.0
    assert ctrl.is_due() is False
    assert ctrl.cancel()["cancelled"] is True
    clock["t"] = 30.0
    assert ctrl.is_due() is False

    ctrl.request_shutdown()
    clock["t"] = 50.0
    assert ctrl.is_due() is True
    assert ctrl.cancel()["cancelled"] is False


def test_0269_0398_dependency_safety() -> None:
    with pytest.raises(importlib.metadata.PackageNotFoundError):
        importlib.metadata.version("orjson")
    with pytest.raises(importlib.metadata.PackageNotFoundError):
        importlib.metadata.version("llama-cpp-python")
    assert (REPO_ROOT / "DEPS_AUDIT.md").is_file()


def test_0264_0320_0399_docs_and_acl_script() -> None:
    assert (REPO_ROOT / "PORTS.md").is_file()
    assert (REPO_ROOT / "DISASTER_RECOVERY.md").is_file()
    acl_script = REPO_ROOT / "scripts" / "lock_context_bus_acl.ps1"
    assert acl_script.is_file()
    assert "icacls" in acl_script.read_text(encoding="utf-8")
