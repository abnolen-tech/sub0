"""Fail-closed, strictly read-only Home Assistant OS health probe.

Uses HA_URL (default http://192.168.1.192 on HAOS 18.4 port 80) and HA_TOKEN
loaded via Windows Credential Manager target 'Sub0/HA_TOKEN' first, with
process environment fallback only. Never prints or returns secret tokens.
"""

from __future__ import annotations

import ipaddress
import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from sub0.credman import get_sub0_secret

DEFAULT_HA_URL = "http://192.168.1.192"
HA_TOKEN_ENV_NAME = "HA_TOKEN"
HA_TOKEN_CRED_TARGET = "Sub0/HA_TOKEN"
_ALLOWED_LOCAL_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_TAILSCALE_NET = ipaddress.IPv4Network("100.64.0.0/10")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Fail-closed HTTP redirect handler preventing SSRF via 3xx redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def validate_ha_url(url: str) -> str:
    """Validate that HA_URL uses http(s) and targets only local/LAN/Tailscale/.local hosts."""
    clean = str(url or "").strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("HA_URL must use http or https.")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError("HA_URL must not contain credentials, query strings, or fragments.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("HA_URL missing hostname.")
    if host in _ALLOWED_LOCAL_HOSTS or host.endswith(".local"):
        return clean
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or (ip.version == 4 and ip in _TAILSCALE_NET):
            return clean
    except ValueError:
        pass
    raise ValueError(f"Non-local HA_URL blocked: {host!r}")


def load_ha_config(
    *,
    ha_url: str | None = None,
    env: Mapping[str, str] | None = None,
    cred_reader: Callable[[str], str | None] | None = None,
) -> tuple[str, str | None, str]:
    """Return (validated_ha_url, token_or_none, token_source)."""
    source = os.environ if env is None else env
    raw_url = ha_url if ha_url is not None else (source.get("HA_URL") or DEFAULT_HA_URL)
    base_url = validate_ha_url(raw_url)
    token, token_source = get_sub0_secret(
        HA_TOKEN_ENV_NAME,
        cred_target=HA_TOKEN_CRED_TARGET,
        env=source,
        cred_reader=cred_reader,
    )
    return base_url, token, token_source


def probe_ha_api(
    *,
    ha_url: str | None = None,
    env: Mapping[str, str] | None = None,
    cred_reader: Callable[[str], str | None] | None = None,
    timeout: float = 2.0,
    opener: Any | None = None,
    method: str = "GET",
) -> dict[str, Any]:
    """Probe GET {HA_URL}/api/ read-only. Fails closed when HA_TOKEN is unset."""
    normalized_method = str(method or "").strip().upper()
    if normalized_method != "GET":
        raise ValueError(f"HA health probe is strictly read-only (GET only), got {normalized_method!r}.")

    base_url, token, token_source = load_ha_config(
        ha_url=ha_url,
        env=env,
        cred_reader=cred_reader,
    )
    api_url = f"{base_url}/api/"
    if not token:
        return {
            "ok": False,
            "status": "missing_token",
            "url": api_url,
            "token_source": token_source,
            "cred_target": HA_TOKEN_CRED_TARGET,
            "read_only": True,
        }

    req = urllib.request.Request(
        api_url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    http_opener = (
        opener
        if opener is not None
        else urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    )
    try:
        with http_opener.open(req, timeout=timeout) as resp:
            status_code = int(getattr(resp, "status", resp.getcode()))
            if status_code == 200:
                msg = ""
                try:
                    payload = json.loads(resp.read(4096).decode("utf-8", errors="ignore"))
                    if isinstance(payload, dict) and isinstance(payload.get("message"), str):
                        msg = payload["message"].replace(token, "[REDACTED]")[:120]
                except (OSError, ValueError, TypeError):
                    msg = ""
                return {
                    "ok": True,
                    "status": "online",
                    "http_status": status_code,
                    "url": api_url,
                    "token_source": token_source,
                    "read_only": True,
                    "message": msg,
                }
            status_label = "unauthorized" if status_code in {401, 403} else "http_error"
            return {
                "ok": False,
                "status": status_label,
                "http_status": status_code,
                "url": api_url,
                "token_source": token_source,
                "read_only": True,
            }
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        status_label = "unauthorized" if code in {401, 403} else "http_error"
        return {
            "ok": False,
            "status": status_label,
            "http_status": code,
            "url": api_url,
            "token_source": token_source,
            "read_only": True,
        }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "ok": False,
            "status": "unreachable",
            "error": type(exc).__name__,
            "url": api_url,
            "token_source": token_source,
            "read_only": True,
        }
