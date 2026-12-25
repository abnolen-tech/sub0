"""Pydantic v2 strict fail-fast Settings for Sub0 (Wave 0 ID: 0108)."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_TAILSCALE_NET = ipaddress.IPv4Network("100.64.0.0/10")


class Sub0StrictSettings(BaseModel):
    """Fail-fast typed configuration schema forbidding unknown fields and coercion."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    qwen4_api_base: str = Field(default="http://127.0.0.1:8080/v1")
    allow_remote_paid: bool = Field(default=False)
    dry_run_default: bool = Field(default=True)
    wallbox_ocpp_enabled: bool = Field(default=False)
    pc_shutdown_cooldown_sec: int = Field(default=300, ge=60, le=3600)
    pc_shutdown_grace_sec: int = Field(default=15, ge=5, le=120)
    ups_shutdown_threshold_pct: int = Field(default=20, ge=5, le=50)
    audit_db_path: str = Field(default=".sub0/security_audit.db")

    @field_validator("qwen4_api_base")
    @classmethod
    def _validate_local_base(cls, val: str) -> str:
        parsed = urlparse(val.strip())
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError("qwen4_api_base must use http or https.")
        host = (parsed.hostname or "").strip().lower()
        if not host:
            raise ValueError("qwen4_api_base missing hostname.")
        if host in _LOOPBACK_HOSTS:
            return val.strip()
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or (ip.version == 4 and ip in _TAILSCALE_NET):
                return val.strip()
        except ValueError:
            pass
        raise ValueError(f"Non-local qwen4_api_base blocked: {host!r}")

    @field_validator("allow_remote_paid")
    @classmethod
    def _forbid_paid(cls, val: bool) -> bool:
        if val is not False:
            raise ValueError("Sub0 strictly enforces allow_remote_paid=False ($0.00 invariant).")
        return val

    @field_validator("audit_db_path")
    @classmethod
    def _validate_db_path(cls, val: str) -> str:
        clean = val.strip()
        if not clean or ".." in Path(clean).parts:
            raise ValueError("audit_db_path must be a non-empty path without '..' traversal.")
        return clean

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Sub0StrictSettings":
        kwargs: dict[str, object] = {}
        if "QWEN4_API_BASE" in env and env["QWEN4_API_BASE"].strip():
            kwargs["qwen4_api_base"] = env["QWEN4_API_BASE"].strip()
        if "SUB0_WALLBOX_OCPP_ENABLED" in env:
            kwargs["wallbox_ocpp_enabled"] = env["SUB0_WALLBOX_OCPP_ENABLED"].strip().lower() in {"1", "true", "yes"}
        return cls(**kwargs)
