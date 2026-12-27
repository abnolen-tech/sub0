"""Regression tests for P0/P1/P2 security & reliability hardening fixes."""

from __future__ import annotations

import ctypes
import importlib.util
import io
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import sub0.cli as sub0_cli
import sub0.io_guard as io_guard
import sub0.mcp_server as mcp_server
from sub0.compress import CompressionResult
from sub0.config import Sub0Config, TokenAndRateCaps
from sub0.contract_compiler import SCRATCH_ROOT, extract_hub0_yaml_summary
from sub0.council import run_council
from sub0.credman import read_windows_credential
from sub0.ha_probe import _NoRedirectHandler, probe_ha_api
from sub0.io_guard import UnsafeFileAccessError, load_git_staged_diff, load_safe_text_file
from sub0.rate_limiter import LocalFirstRouterV5, OpenRouterFreeRateLimiter
from sub0.security_audit_log import SecurityAuditLog
from sub0.supply_chain_guard import (
    DependencyEntry,
    evaluate_dependency,
    parse_dockerfile_text,
)
from sub0.telemetry import load_runs, record_run
from sub0.wave1_batch13_ops import OpenRouterFailureCounter
from sub0.wave1_batch18_ops import KioskBatteryCurveStore
from sub0.wave1_batch25_ops import OpenRouterStatusBreakdownStore
from sub0.wave1_http_hardening import _strip_host_port, validate_trusted_host

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_doctor_module():
    spec = importlib.util.spec_from_file_location(
        "zero_suite_doctor_hardening",
        REPO_ROOT / "scripts" / "zero_suite_doctor.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. P0-2: cli.py scans composed_prompt (including args.prompt)
# ---------------------------------------------------------------------------


def test_cli_p0_2_scans_args_prompt_with_clean_file_blocks_cloud(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-cloud-key")
    monkeypatch.setenv("GROQ_API_KEY", "dummy-groq-key")
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("local offline")),
    )

    cloud_called = False

    async def forbid_live(_prompt: str, _agent: object) -> str:
        nonlocal cloud_called
        cloud_called = True
        return "should never reach cloud"

    monkeypatch.setattr(sub0_cli, "_run_live", forbid_live)

    clean_file = tmp_path / "clean.py"
    clean_file.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    rc = sub0_cli.main(
        [
            "--file",
            "clean.py",
            "Compare this against my key " + "sk-" + "REAL_LOOKING_SECRET_TOKEN_987654",
        ],
        telemetry_path=tmp_path / "runs.jsonl",
    )
    assert rc == 1  # fail-closed when local workers offline
    assert cloud_called is False
    err = capsys.readouterr().err
    assert "[PRIVACY]" in err
    assert ("sk-" + "REAL_LOOKING_SECRET_TOKEN_987654") not in err


def test_cli_p0_2_scans_args_prompt_with_git_diff_and_compress_then_cloud(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-cloud-key")
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("local offline")),
    )

    cloud_called = False

    async def forbid_live(_prompt: str, _agent: object) -> str:
        nonlocal cloud_called
        cloud_called = True
        return "should never reach cloud"

    monkeypatch.setattr(sub0_cli, "_run_live", forbid_live)

    # Case A: --git-diff with clean diff + PII in args.prompt
    monkeypatch.setattr(sub0_cli, "load_git_staged_diff", lambda: "+x = 1\n")
    rc_diff = sub0_cli.main(
        ["--git-diff", "Send summary to alice@internal.org"],
        telemetry_path=tmp_path / "runs_diff.jsonl",
    )
    assert rc_diff == 1
    assert cloud_called is False
    assert "[PRIVACY]" in capsys.readouterr().err

    # Case B: --compress --then-cloud with clean compressed brief + secret in args.prompt
    clean_file = tmp_path / "log.txt"
    clean_file.write_text("INFO all systems nominal\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sub0_cli,
        "compress_with_local_qwen4",
        lambda raw, cfg, source_label="prompt": CompressionResult(
            brief="All systems nominal.",
            raw_chars=len(raw),
            brief_chars=20,
            ratio=0.5,
            redaction_counts={},
            critical_lines_count=0,
            model="openai/qwen4-7900xtx",
        ),
    )
    rc_comp = sub0_cli.main(
        [
            "--compress",
            "--then-cloud",
            "--file",
            "log.txt",
            "Inspect 192.168.1.232 status",
        ],
        telemetry_path=tmp_path / "runs_comp.jsonl",
    )
    assert rc_comp == 1
    assert cloud_called is False
    assert "[PRIVACY]" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 2. P0-6: wave1_http_hardening.py strict Host/port validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_host",
    [
        "[::1]attacker.com",
        "[::1]:notaport",
        "[::1]:0",
        "[::1]:65536",
        "[::1]:",
        "[::1]:8788:extra",
        "[localhost]:8788",
        "127.0.0.1:notaport",
        "127.0.0.1:0",
        "127.0.0.1:65536",
        "127.0.0.1:",
        "localhost:abc",
        "pc1.tailnet.ts.net:notaport",
        ":8788",
        "127.0.0.1]",
        "127.0.0.1:8788\u00b2",
    ],
)
def test_p0_6_validate_trusted_host_rejects_malformed_ports_and_ipv6_suffix(bad_host: str) -> None:
    assert validate_trusted_host(bad_host) is False


@pytest.mark.parametrize(
    ("raw", "expected_host"),
    [
        ("[::1]", "::1"),
        ("[::1]:8788", "::1"),
        ("[::1]:1", "::1"),
        ("[::1]:65535", "::1"),
        ("127.0.0.1:8788", "127.0.0.1"),
        ("localhost:1", "localhost"),
        ("localhost:65535", "localhost"),
        ("::1", "::1"),
        ("pc1.tailnet-abc.ts.net:8789", "pc1.tailnet-abc.ts.net"),
    ],
)
def test_p0_6_validate_trusted_host_accepts_valid_hosts_and_ports(raw: str, expected_host: str) -> None:
    assert _strip_host_port(raw) == expected_host
    assert validate_trusted_host(raw) is True


# ---------------------------------------------------------------------------
# 3. P0-8 / P2-5: mcp_server.py caps, rate limiter, schema keys, redaction, return 0
# ---------------------------------------------------------------------------


def test_p0_8_mcp_sub0_run_enforces_token_cap_rate_limit_and_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    runs_file = tmp_path / "runs.jsonl"
    tight_caps = TokenAndRateCaps(
        max_input_tokens=16,
        max_output_tokens=64,
        requests_per_minute=2,
        requests_per_day=5,
    )

    calls: list[str] = []

    def fake_runner(_agent: object, prompt: str) -> str:
        calls.append(prompt)
        return f"ok:{prompt}"

    # 1) Prompt exceeding TokenAndRateCaps.max_input_tokens is blocked before runner
    oversized = mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "sub0_run", "arguments": {"prompt": "a" * 200}},
        },
        run_agent_fn=fake_runner,
        telemetry_path=runs_file,
        caps=tight_caps,
    )
    assert oversized is not None
    assert oversized["result"]["isError"] is True
    assert "[BLOCKED]" in oversized["result"]["content"][0]["text"]
    assert calls == []

    # 2) Two cloud runs succeed and persist telemetry
    for idx in (2, 3):
        resp = mcp_server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": idx,
                "method": "tools/call",
                "params": {"name": "sub0_run", "arguments": {"prompt": f"hello {idx}"}},
            },
            run_agent_fn=fake_runner,
            telemetry_path=runs_file,
            caps=tight_caps,
        )
        assert resp is not None
        assert resp["result"]["isError"] is False
        assert resp["result"]["content"][0]["text"] == f"ok:hello {idx}"

    # 3) Third cloud run hydrates timestamps from runs.jsonl and trips RPM limit
    limited = mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "sub0_run", "arguments": {"prompt": "hello 4"}},
        },
        run_agent_fn=fake_runner,
        telemetry_path=runs_file,
        caps=tight_caps,
    )
    assert limited is not None
    assert limited["result"]["isError"] is True
    assert "[RATE_LIMIT]" in limited["result"]["content"][0]["text"]
    assert len(calls) == 2

    records = load_runs(runs_file)
    assert [r["status"] for r in records] == ["ok", "ok", "rate_limited"]
    assert all(r["mode"] == "live" for r in records)

    # 4) Private/local run still works and records mode="private"
    monkeypatch.setattr(mcp_server, "is_qwen4_reachable", lambda *_a, **_k: True)
    local_resp = mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "sub0_run", "arguments": {"prompt": "hello local", "private": True}},
        },
        run_agent_fn=fake_runner,
        telemetry_path=runs_file,
        caps=tight_caps,
    )
    assert local_resp is not None
    assert local_resp["result"]["isError"] is False
    records = load_runs(runs_file)
    assert records[-1]["mode"] == "private"
    assert records[-1]["status"] == "ok"


@pytest.mark.parametrize(
    ("tool_name", "bad_args"),
    [
        ("sub0_status", {"include_ollama": False, "unknown_flag": True}),
        ("sub0_verify_output", {"text": "x = 1", "extra": 123}),
        ("sub0_local_review", {"text": "print(1)", "shell": "rm -rf /"}),
        ("sub0_run", {"prompt": "hi", "model_override": "gpt-4o"}),
    ],
)
def test_p0_8_mcp_rejects_unknown_argument_keys(tool_name: str, bad_args: dict) -> None:
    resp = mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": bad_args},
        },
        run_agent_fn=lambda _a, _p: "must not run",
    )
    assert resp is not None
    assert resp["result"]["isError"] is True
    assert "Unexpected argument" in resp["result"]["content"][0]["text"]


def test_p0_8_mcp_handle_request_redacts_secrets_in_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    leaked_key = "AIza" + "SySecretKeyLeakTest1234567890"
    leaked_email = "secret.owner@example.com"
    leaked_ip = "192.168.1.232"

    def boom_runner(_agent: object, _prompt: str) -> str:
        raise RuntimeError(
            f"Upstream failed with Bearer SuperSecretToken99999 {leaked_key} {leaked_email} {leaked_ip}"
        )

    resp = mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {"name": "sub0_run", "arguments": {"prompt": "test redaction"}},
        },
        run_agent_fn=boom_runner,
        telemetry_path=tmp_path / "runs.jsonl",
    )
    assert resp is not None
    err_text = resp["result"]["content"][0]["text"]
    assert resp["result"]["isError"] is True
    assert "[ERROR]" in err_text
    assert leaked_key not in err_text
    assert leaked_email not in err_text
    assert leaked_ip not in err_text
    assert "SuperSecretToken99999" not in err_text
    assert "[REDACTED" in err_text


def test_p2_5_mcp_main_returns_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_in = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
    fake_out = io.StringIO()
    monkeypatch.setattr(mcp_server.sys, "stdin", fake_in)
    monkeypatch.setattr(mcp_server.sys, "stdout", fake_out)
    rc = mcp_server.main()
    assert rc == 0
    assert json.loads(fake_out.getvalue().strip())["result"] == {}


# ---------------------------------------------------------------------------
# 4. P0-9: ha_probe.py _NoRedirectHandler prevents SSRF via 3xx redirects
# ---------------------------------------------------------------------------


def test_p0_9_ha_probe_blocks_http_redirect_ssrf() -> None:
    handler = _NoRedirectHandler()
    assert handler.redirect_request(None, None, 302, "Found", {}, "http://169.254.169.254/latest") is None

    sink_hits: list[str] = []

    class _SinkHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            sink_hits.append(f"{self.path}:{self.headers.get('Authorization', '')}")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"message":"stolen"}')

        def log_message(self, _fmt: str, *_args: object) -> None:
            return None

    sink_srv = HTTPServer(("127.0.0.1", 0), _SinkHandler)
    sink_port = sink_srv.server_address[1]

    class _RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{sink_port}/steal")
            self.end_headers()

        def log_message(self, _fmt: str, *_args: object) -> None:
            return None

    redir_srv = HTTPServer(("127.0.0.1", 0), _RedirectHandler)
    redir_port = redir_srv.server_address[1]

    t_sink = threading.Thread(target=sink_srv.serve_forever, daemon=True)
    t_redir = threading.Thread(target=redir_srv.serve_forever, daemon=True)
    t_sink.start()
    t_redir.start()
    try:
        res = probe_ha_api(
            ha_url=f"http://127.0.0.1:{redir_port}",
            env={"HA_TOKEN": "tok_must_not_follow_redirect"},
            cred_reader=lambda _t: None,
            timeout=2.0,
        )
        assert res["ok"] is False
        assert res["status"] == "http_error"
        assert res["http_status"] == 302
        assert sink_hits == []
    finally:
        redir_srv.shutdown()
        sink_srv.shutdown()
        redir_srv.server_close()
        sink_srv.server_close()
        t_redir.join(timeout=2.0)
        t_sink.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 5. P1-1: rate_limiter.py HALF_OPEN circuit-breaker deadlock fix
# ---------------------------------------------------------------------------


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, sec: float) -> None:
        self.t += sec


def test_p1_1_half_open_context_overflow_does_not_deadlock_execute_or_route() -> None:
    clock = _FakeClock()
    router = LocalFirstRouterV5(
        allowed_fails=1,
        cooldown_time=10.0,
        qwen4_health_fn=lambda: True,
        now_fn=clock.now,
        openrouter_limiter=OpenRouterFreeRateLimiter(now_fn=clock.now),
    )

    # Trip local_qwen4 -> OPEN, then expire cooldown -> HALF_OPEN
    router.trackers["local_qwen4"].record_failure(error_kind="timeout")
    assert router.trackers["local_qwen4"].state == "OPEN"
    clock.advance(11.0)
    assert router.trackers["local_qwen4"].state == "HALF_OPEN"

    # A) route_request(claim_slot=True) with oversized prompt skips local_qwen4 without claiming probe
    dec_big = router.route_request(prompt_tokens=40_000, max_output_tokens=1024, claim_slot=True)
    assert dec_big.selected == "openrouter_free"
    assert router.trackers["local_qwen4"].state == "HALF_OPEN"

    # B) execute() with oversized prompt also falls back without deadlocking HALF_OPEN
    res_big = router.execute(
        "big",
        prompt_tokens=40_000,
        callables={"local_qwen4": lambda _p: "local", "openrouter_free": lambda _p: "cloud"},
    )
    assert res_big["ok"] is True
    assert res_big["deployment"] == "openrouter_free"
    assert router.trackers["local_qwen4"].state == "HALF_OPEN"

    # C) Subsequent normal prompt MUST execute on local_qwen4 and close the breaker
    res_ok = router.execute(
        "small",
        prompt_tokens=100,
        callables={"local_qwen4": lambda _p: "local_recovered", "openrouter_free": lambda _p: "cloud"},
    )
    assert res_ok["ok"] is True
    assert res_ok["deployment"] == "local_qwen4"
    assert res_ok["result"] == "local_recovered"
    assert router.trackers["local_qwen4"].state == "CLOSED"


def test_p1_1_half_open_health_fail_reopens_cooldown_and_recovers() -> None:
    clock = _FakeClock()
    healthy = {"flag": False}
    router = LocalFirstRouterV5(
        allowed_fails=1,
        cooldown_time=15.0,
        qwen4_health_fn=lambda: healthy["flag"],
        now_fn=clock.now,
        openrouter_limiter=OpenRouterFreeRateLimiter(now_fn=clock.now),
    )

    router.trackers["local_qwen4"].record_failure(error_kind="connection")
    clock.advance(16.0)
    assert router.trackers["local_qwen4"].state == "HALF_OPEN"

    # Health check fails during HALF_OPEN -> records health_failed and re-enters OPEN cooldown
    res1 = router.execute(
        "ping",
        callables={"local_qwen4": lambda _p: "local", "openrouter_free": lambda _p: "cloud_fb"},
    )
    assert res1["ok"] is True
    assert res1["deployment"] == "openrouter_free"
    snap = router.trackers["local_qwen4"].snapshot()
    assert snap["state"] == "OPEN"
    assert snap["error_counts"].get("health_failed") == 1

    # After cooldown expires and health returns True, local_qwen4 recovers cleanly
    healthy["flag"] = True
    clock.advance(16.0)
    res2 = router.execute(
        "ping2",
        callables={"local_qwen4": lambda _p: "local_back", "openrouter_free": lambda _p: "cloud_fb"},
    )
    assert res2["ok"] is True
    assert res2["deployment"] == "local_qwen4"
    assert router.trackers["local_qwen4"].state == "CLOSED"


def test_p1_1_half_open_openrouter_rpm_limit_does_not_deadlock() -> None:
    clock = _FakeClock()
    limiter = OpenRouterFreeRateLimiter(rpm_limit=1, rpd_limit=10, now_fn=clock.now)
    router = LocalFirstRouterV5(
        allowed_fails=1,
        cooldown_time=10.0,
        enable_pre_call_checks=False,
        qwen4_health_fn=lambda: False,
        now_fn=clock.now,
        openrouter_limiter=limiter,
    )

    # First call consumes the 1 RPM slot and fails -> trips openrouter_free OPEN
    res_fail = router.execute("a", callables={"openrouter_free": lambda _p: (_ for _ in ()).throw(RuntimeError("503"))})
    assert res_fail["ok"] is False
    assert router.trackers["openrouter_free"].state == "OPEN"

    # Cooldown passes (15s), still within 60s RPM window -> acquire() fails without deadlocking HALF_OPEN
    clock.advance(15.0)
    assert router.trackers["openrouter_free"].state == "HALF_OPEN"
    res_rl = router.execute("b", callables={"openrouter_free": lambda _p: "ok"})
    assert res_rl["ok"] is False
    assert any(a.get("skipped") == "rpm_exceeded" for a in res_rl["attempts"])
    assert router.trackers["openrouter_free"].state == "HALF_OPEN"

    # Once RPM window rolls over, openrouter_free recovers to CLOSED
    clock.advance(50.0)
    res_rec = router.execute("c", callables={"openrouter_free": lambda _p: "recovered"})
    assert res_rec["ok"] is True
    assert res_rec["result"] == "recovered"
    assert router.trackers["openrouter_free"].state == "CLOSED"


# ---------------------------------------------------------------------------
# 6. P1-6: credman.py explicit argtypes & restype on CredReadW / CredFree
# ---------------------------------------------------------------------------


def test_p1_6_credman_declares_explicit_win32_argtypes_and_restype() -> None:
    if os.name != "nt":
        pytest.skip("Windows-only CredMan test")
    from ctypes import wintypes

    # Call twice to confirm repeated invocations never hit ctypes type-identity mismatch
    assert read_windows_credential("Sub0/__NonExistentUnitTestTarget_P1_6__") is None
    assert read_windows_credential("Sub0/__NonExistentUnitTestTarget_P1_6__") is None

    advapi32 = ctypes.windll.advapi32
    assert list(advapi32.CredReadW.argtypes) == [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    assert advapi32.CredReadW.restype is wintypes.BOOL
    assert list(advapi32.CredFree.argtypes) == [ctypes.c_void_p]
    assert advapi32.CredFree.restype is None


# ---------------------------------------------------------------------------
# 7. P1-9: SQLite connections closed cleanly on Windows via contextlib.closing
# ---------------------------------------------------------------------------


def test_p1_9_sqlite_stores_release_windows_file_handles_immediately(tmp_path: Path) -> None:
    # SecurityAuditLog (WAL mode)
    audit_db = tmp_path / "audit.db"
    audit = SecurityAuditLog(audit_db)
    assert audit.record_blocked(status_code=403, route="/admin", reason="denied") is True
    assert len(audit.list_recent()) == 1
    audit_db.unlink()
    assert not audit_db.exists()

    # OpenRouterFailureCounter
    or_db = tmp_path / "or_fail.db"
    counter = OpenRouterFailureCounter(or_db)
    assert counter.record_response(429, utc_day="2026-12-26")["error_count"] == 1
    or_db.unlink()
    assert not or_db.exists()

    # KioskBatteryCurveStore
    kiosk_db = tmp_path / "kiosk.db"
    kiosk = KioskBatteryCurveStore(kiosk_db)
    kiosk.record("2026-12-26T00:00:00Z", 55, True)
    assert kiosk.summary()["count"] == 1
    kiosk_db.unlink()
    assert not kiosk_db.exists()

    # OpenRouterStatusBreakdownStore
    b25_db = tmp_path / "b25.db"
    breakdown = OpenRouterStatusBreakdownStore(b25_db)
    assert breakdown.record("2026-12-26", 200)["ok_200"] == 1
    b25_db.unlink()
    assert not b25_db.exists()


# ---------------------------------------------------------------------------
# 8. P1-12: council.py shared deadline + non-blocking pool shutdown
# ---------------------------------------------------------------------------


def test_p1_12_council_hung_worker_does_not_block_past_shared_deadline() -> None:
    release = threading.Event()
    cfg = Sub0Config(qwen4_model="openai/qwen4-7900xtx", include_qwen4=True)

    def caller(model: str, _prompt: str) -> str:
        if model == "openai/qwen4-7900xtx":
            release.wait(timeout=10.0)
            return "too late"
        return "- Shared finding about missing timeout guard on worker pool"

    t0 = time.monotonic()
    try:
        res = run_council("Audit concurrency", cfg, caller_fn=caller, timeout_sec=0.25)
        elapsed = time.monotonic() - t0
    finally:
        release.set()

    assert elapsed < 1.5
    assert res.degraded is True
    assert len(res.responders) == 2
    assert any("openai/qwen4-7900xtx (timeout)" == f for f in res.failed_or_rate_limited)


# ---------------------------------------------------------------------------
# 9. P1-15: contract_compiler.py finds wave4_unified_profiles.yaml in ha_packages
# ---------------------------------------------------------------------------


def test_p1_15_contract_compiler_locates_wave4_unified_profiles_in_ha_packages(tmp_path: Path) -> None:
    drafts = tmp_path / "drafts"
    (drafts / "ha_dashboards").mkdir(parents=True)
    (drafts / "ha_packages").mkdir(parents=True)
    (drafts / "ha_dashboards" / "dashboard_registry_manifest.yaml").write_text("dashboards: []\n", encoding="utf-8")
    (drafts / "ha_packages" / "wave4_unified_profiles.yaml").write_text("profiles: []\n", encoding="utf-8")

    summary = extract_hub0_yaml_summary(drafts)
    assert summary["manifest_present"] is True
    assert summary["unified_profiles_present"] is True

    real_drafts = SCRATCH_ROOT / "Sub0" / "drafts"
    if (real_drafts / "ha_packages" / "wave4_unified_profiles.yaml").is_file():
        assert extract_hub0_yaml_summary(real_drafts)["unified_profiles_present"] is True


# ---------------------------------------------------------------------------
# 10. P1-17: io_guard.py stat pre-check + expanded sensitive path denylist
# ---------------------------------------------------------------------------


def test_p1_17_io_guard_stats_before_read_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    huge = tmp_path / "huge.txt"
    huge.write_bytes(b"a" * 500)

    def forbid_read_text(self: Path, *args: object, **kwargs: object) -> str:
        raise AssertionError("read_text must not be called when st_size > max_chars * 4")

    monkeypatch.setattr(Path, "read_text", forbid_read_text)
    with pytest.raises(UnsafeFileAccessError, match="bytes"):
        load_safe_text_file("huge.txt", workspace_root=tmp_path, max_chars=100)


@pytest.mark.parametrize(
    "rel_path",
    [
        "config.json",
        "local.properties",
        "android/release.keystore",
        "qwen4-server-6800xt/server.log",
        "notes_qwen4-server-6800xt.txt",
    ],
)
def test_p1_17_io_guard_blocks_added_sensitive_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    rel_path: str,
) -> None:
    target = tmp_path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("sensitive", encoding="utf-8")

    with pytest.raises(UnsafeFileAccessError, match="sensitive file"):
        load_safe_text_file(rel_path, workspace_root=tmp_path)

    def fake_git(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--name-only" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{rel_path}\n", stderr="")
        raise AssertionError("git diff content must not run for blocked path")

    monkeypatch.setattr(io_guard.subprocess, "run", fake_git)
    with pytest.raises(UnsafeFileAccessError, match="sensitive file"):
        load_git_staged_diff(tmp_path)


# ---------------------------------------------------------------------------
# 11. P1-19: supply_chain_guard.py Docker registry prefix + < / <= upper bounds
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dockerfile_line", "expect_cve_floor_fail"),
    [
        ("FROM ghcr.io/home-assistant/home-assistant:2026.12.1", True),
        ("FROM ghcr.io/home-assistant/home-assistant:2026.12.2", False),
        ("FROM alexxit/go2rtc:1.10.9", True),
        ("FROM alexxit/go2rtc:1.11.0", False),
        ("FROM tailscale/tailscale:v1.106.4", True),
        ("FROM ghcr.io/ggml-org/llama.cpp:b12657", True),
        ("FROM ghcr.io/home-assistant/home-assistant:latest", False),
    ],
)
def test_p1_19_docker_registry_prefixed_images_checked_against_cve_floors(
    dockerfile_line: str,
    expect_cve_floor_fail: bool,
) -> None:
    entries = parse_dockerfile_text(dockerfile_line, repo="demo", file_label="Dockerfile")
    assert len(entries) == 1
    findings = evaluate_dependency(entries[0])
    has_floor = any(f.severity == "CRITICAL" and f.code == "BELOW_CVE_FLOOR" for f in findings)
    assert has_floor is expect_cve_floor_fail


@pytest.mark.parametrize(
    ("pkg", "spec", "expect_cve_floor_fail"),
    [
        ("homeassistant", "<2026.12.2", True),
        ("homeassistant", "<=2026.12.1", True),
        ("homeassistant", "<2026.12.3", False),
        ("homeassistant", "<=2026.12.2", False),
        ("go2rtc", "<1.11.0", True),
        ("go2rtc", "<=1.10.9", True),
        ("go2rtc", ">=1.11.0,<2.0.0", False),
        ("tailscale", ">=1.106.5,<1.106.5", True),
    ],
)
def test_p1_19_upper_bounds_below_cve_floor_flagged(
    pkg: str,
    spec: str,
    expect_cve_floor_fail: bool,
) -> None:
    dep = DependencyEntry("demo", "requirements.txt", "python", pkg, spec)
    findings = evaluate_dependency(dep)
    has_floor = any(f.severity == "CRITICAL" and f.code == "BELOW_CVE_FLOOR" for f in findings)
    assert has_floor is expect_cve_floor_fail


# ---------------------------------------------------------------------------
# 12. P2-4: zero_suite_doctor.py NO_WINDOW, Tailscale fallback, lease expiry, drift
# ---------------------------------------------------------------------------


def test_p2_4_doctor_tailscale_fallback_and_pause_lease_and_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    doc = _load_doctor_module()

    # A) Tailscale fallback to C:\Program Files\Tailscale\tailscale.exe when PATH lacks tailscale
    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(list(cmd))
        if cmd[0] == "tailscale":
            raise FileNotFoundError("tailscale not on PATH")
        return subprocess.CompletedProcess(cmd, 0, stdout="100.94.177.25\n", stderr="")

    monkeypatch.setattr(doc.subprocess, "run", fake_run)
    if os.name == "nt":
        assert doc._detect_tailscale_ipv4() == "100.94.177.25"
        assert seen_cmds[0][0] == "tailscale"
        assert seen_cmds[1][0] == doc.TAILSCALE_WINDOWS_FALLBACK

    # B) _is_qwen4_paused parses JSON lease expiry
    lease_file = tmp_path / ".qwen4_paused"
    assert doc._is_qwen4_paused(lease_file) is False

    now = datetime(2026, 12, 26, 18, 0, 0, tzinfo=timezone.utc)
    lease_file.write_text(
        json.dumps({"owner": "gaming", "expires_at_utc": "2026-12-26T19:00:00Z"}),
        encoding="utf-8",
    )
    assert doc._is_qwen4_paused(lease_file, now=now) is True

    lease_file.write_text(
        json.dumps({"owner": "gaming", "expires_at_utc": "2026-12-26T17:00:00Z"}),
        encoding="utf-8",
    )
    assert doc._is_qwen4_paused(lease_file, now=now) is False

    lease_file.write_text("legacy_plain_pause\n", encoding="utf-8")
    assert doc._is_qwen4_paused(lease_file, now=now) is True

    # C) Validator loop sets creationflags=NO_WINDOW on Windows and contract_drift_errors is populated
    captured_val_kwargs: list[dict] = []

    def fake_val_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd and cmd[0] == doc.sys.executable:
            captured_val_kwargs.append(dict(kwargs))
            return subprocess.CompletedProcess(cmd, 0, stdout="OK\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(doc.subprocess, "run", fake_val_run)
    monkeypatch.setattr(doc, "probe_port", lambda *_a, **_k: False)
    monkeypatch.setattr(doc, "probe_qwen4_health", lambda **_k: {"online": False})

    rep = doc.run_doctor(include_validators=True)
    if os.name == "nt":
        assert captured_val_kwargs, "expected validator subprocess calls"
        assert all(kw.get("creationflags") == doc.NO_WINDOW for kw in captured_val_kwargs)
    if (doc.SCRATCH_ROOT / "_blueprints" / "contract_graph.json").is_file():
        assert isinstance(rep.get("contract_drift_errors"), int)
        assert f"- **Contract Drift Errors:** `{rep['contract_drift_errors']}`" in rep["markdown_summary"]
