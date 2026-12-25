"""Sub0 Wave 0 runtime safety guards (IDs: 0182, 0266, 0267, 0268, 0314)."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable


def evaluate_ups_shutdown(
    charge_pct: float | int | None,
    *,
    on_battery: bool,
    threshold_pct: float = 20.0,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Evaluate graceful PC shutdown trigger on low UPS battery (0182)."""
    if (
        not isinstance(on_battery, bool)
        or charge_pct is None
        or isinstance(charge_pct, bool)
        or not isinstance(charge_pct, (int, float))
    ):
        return {"trigger": False, "reason": "invalid_telemetry", "dry_run": bool(dry_run)}
    pct = max(0.0, min(100.0, float(charge_pct)))
    should_trigger = bool(on_battery and pct <= float(threshold_pct))
    return {
        "trigger": should_trigger,
        "charge_pct": pct,
        "on_battery": on_battery,
        "threshold_pct": float(threshold_pct),
        "action": "graceful_shutdown" if should_trigger else "noop",
        "dry_run": bool(dry_run),
        "reason": "ups_low_battery" if should_trigger else "nominal",
    }


def is_wallbox_ocpp_enabled(feature_flag: bool | None = None) -> bool:
    """Keep wallbox_ocpp_server.py strictly dormant unless explicitly opted in (0266)."""
    return feature_flag is True


def require_explicit_live_opt_in(*, dry_run: bool = True) -> None:
    """Require explicit dry_run=False for destructive test/action runners (0267)."""
    if dry_run is not False:
        raise PermissionError("Destructive action blocked: pass explicit dry_run=False to execute.")


class ShutdownCooldownGate:
    """Restrict /pc/shutdown calls to at most 1 per 5 minutes (300s) (0268)."""

    def __init__(
        self,
        *,
        cooldown_sec: float = 300.0,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cooldown_sec = max(1.0, float(cooldown_sec))
        self._now = now_fn
        self._lock = threading.Lock()
        self._last_allowed: float | None = None

    def try_acquire(self) -> tuple[bool, float]:
        now = float(self._now())
        with self._lock:
            if self._last_allowed is not None:
                elapsed = now - self._last_allowed
                if elapsed < self.cooldown_sec:
                    return False, round(self.cooldown_sec - elapsed, 2)
            self._last_allowed = now
            return True, 0.0


class PendingShutdownController:
    """Provides a 15-second graceful cancel window before PC shutdown executes (0314)."""

    def __init__(
        self,
        *,
        grace_sec: float = 15.0,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.grace_sec = max(1.0, float(grace_sec))
        self._now = now_fn
        self._lock = threading.Lock()
        self._deadline: float | None = None
        self._cancelled = False

    def request_shutdown(self) -> dict[str, Any]:
        now = float(self._now())
        with self._lock:
            self._deadline = now + self.grace_sec
            self._cancelled = False
            return {"pending": True, "grace_sec": self.grace_sec, "deadline": self._deadline}

    def cancel(self) -> dict[str, Any]:
        now = float(self._now())
        with self._lock:
            if self._deadline is None or now >= self._deadline:
                return {"cancelled": False, "reason": "no_cancellable_shutdown"}
            self._deadline = None
            self._cancelled = True
            return {"cancelled": True, "reason": "user_cancelled_within_grace"}

    def is_due(self) -> bool:
        now = float(self._now())
        with self._lock:
            return self._deadline is not None and not self._cancelled and now >= self._deadline
