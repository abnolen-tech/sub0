"""Wave 1 Batch 1 tests for safety coverage gate (ID 109)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check_safety_coverage.py"


def _load_gate_module():
    spec = importlib.util.spec_from_file_location("check_safety_coverage", SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_0109_safety_modules_meet_coverage_threshold():
    mod = _load_gate_module()
    # Measure safety_guards.py directly without recursive pytest invocation.
    import trace
    from sub0 import safety_guards

    target = mod.SRC_DIR / "sub0" / "safety_guards.py"
    exec_lines = mod.executable_lines(target)
    assert len(exec_lines) >= 30

    def _exercise() -> None:
        safety_guards.evaluate_ups_shutdown(15, on_battery=True)
        safety_guards.evaluate_ups_shutdown(80, on_battery=False)
        safety_guards.evaluate_ups_shutdown(None, on_battery=True)
        safety_guards.is_wallbox_ocpp_enabled(None)
        safety_guards.is_wallbox_ocpp_enabled(True)
        try:
            safety_guards.require_explicit_live_opt_in(dry_run=True)
        except PermissionError:
            pass
        safety_guards.require_explicit_live_opt_in(dry_run=False)
        t = [100.0]
        gate = safety_guards.ShutdownCooldownGate(cooldown_sec=300.0, now_fn=lambda: t[0])
        assert gate.try_acquire()[0] is True
        t[0] = 150.0
        assert gate.try_acquire()[0] is False
        ctrl = safety_guards.PendingShutdownController(grace_sec=15.0, now_fn=lambda: t[0])
        ctrl.request_shutdown()
        assert ctrl.is_due() is False
        assert ctrl.cancel()["cancelled"] is True
        assert ctrl.cancel()["cancelled"] is False
        ctrl.request_shutdown()
        t[0] = 200.0
        assert ctrl.is_due() is True

    tracer = trace.Trace(count=True, trace=False)
    tracer.runfunc(_exercise)
    target_key = str(target.resolve())
    hit = {
        lineno
        for (fname, lineno), count in tracer.results().counts.items()
        if count > 0 and str(Path(fname).resolve()) == target_key
    }
    cov = len(hit & exec_lines) / len(exec_lines) * 100.0
    assert cov >= 85.0, f"Expected >=85% coverage on safety_guards.py, got {cov:.1f}%"
