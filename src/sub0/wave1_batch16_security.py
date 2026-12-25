"""Wave 1 Batch 16 Sub0 HA webhook HMAC & read-only token scope separation (IDs 670, 671).

Pure Python 3 stdlib only. Zero live sockets/API calls, zero .env/secret reads.
Covers Master 1500 Wave 1 IDs: 670, 671 (plus 672 rotate_token.ps1 helper script).
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Mapping

# ID 670: Canonical header for HMAC-SHA256 signed HA-to-Sub0 webhooks.
HA_WEBHOOK_SIG_HEADER: str = "X-Sub0-HA-Signature"

# ID 671: Separated read-only vs write token scope allowlists.
READ_ONLY_HA_ACTIONS: frozenset[str] = frozenset({
    "states.get",
    "history.get",
    "health.get",
    "presence.get",
})
WRITE_HA_ACTIONS: frozenset[str] = frozenset({
    "govee.light.turn_on",
    "govee.light.turn_off",
    "govee.light.brightness",
    "govee.scene.activate",
})


def compute_ha_webhook_signature(body: bytes, secret: str) -> str:
    """Compute sha256=<hex> HMAC signature for inbound HA webhook payload (ID 670)."""
    if not secret:
        raise ValueError("Webhook signing secret must not be empty")
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_ha_webhook_signature(body: bytes, header_value: str | None, secret: str) -> bool:
    """Constant-time verification of X-Sub0-HA-Signature header (ID 670)."""
    if not header_value or not secret:
        return False
    expected = compute_ha_webhook_signature(body, secret)
    return hmac.compare_digest(expected, str(header_value).strip())


def check_ha_token_scope(token_role: str, action: str) -> dict[str, object]:
    """Enforce strict separation between read-only HA reader and Govee-write tokens (ID 671)."""
    role = str(token_role or "").strip().lower()
    act = str(action or "").strip().lower()
    if role == "readonly":
        allowed = act in READ_ONLY_HA_ACTIONS
    elif role == "govee_writer":
        allowed = act in WRITE_HA_ACTIONS
    else:
        allowed = False
    return {
        "allowed": allowed,
        "role": role,
        "action": act,
        "reason": "ok" if allowed else "scope_denied",
    }


def extract_webhook_header(headers: Mapping[str, str]) -> str | None:
    """Case-insensitive lookup of X-Sub0-HA-Signature header (ID 670)."""
    target = HA_WEBHOOK_SIG_HEADER.lower()
    for k, v in headers.items():
        if str(k).lower() == target:
            return str(v)
    return None
