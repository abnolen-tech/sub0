"""Fail-closed $0.00 configuration and guardrails for Sub0."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

from dotenv import load_dotenv


class PaidModelBlockedError(RuntimeError):
    """Raised whenever a request attempts to use a paid, unverified, or disallowed model."""


class UntrustedProviderError(PaidModelBlockedError):
    """Raised whenever a request targets an unapproved provider or non-loopback local host."""


class TokenCapExceededError(PaidModelBlockedError):
    """Raised when configured or requested tokens exceed the $0.00 safety cap."""


class RateLimitExceededError(RuntimeError):
    """Raised when local RPM or RPD rate caps are exceeded."""


FREE_GEMINI_MODELS: frozenset[str] = frozenset(
    {
        "gemini-4-hydrogen",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
        "gemini-2.0-flash-lite",
        "gemma-3-27b-it",
        "gemma-3-12b-it",
        "gemma-3-4b-it",
    }
)

FREE_GROQ_MODELS: frozenset[str] = frozenset(
    {
        "openai/gpt-oss-20b",
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
        "llama-3.3-70b-versatile",
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "qwen/qwen3-32b",
        "gemma2-9b-it",
        "deepseek-r1-distill-llama-70b",
    }
)

FREE_LOCAL_QWEN4_MODELS: frozenset[str] = frozenset({"openai/qwen4-7900xtx"})

# Dec 2026 free-tier API cleanup:
# - GitHub Models was shut down in Jul 2026 and must never be configured or routed.
# - Groq free-tier ceilings tightened Dec 14, 2026 (10 RPM / 100 RPD, 8K TPM / 200K TPD).
RETIRED_PROVIDERS: frozenset[str] = frozenset(
    {
        "github_models",
        "github-models",
        "github",
        "models.inference.ai.azure.com",
    }
)
RETIRED_MODEL_PREFIXES: tuple[str, ...] = ("github/", "github_models/", "github-models/")
GROQ_FREE_RPM = 10
GROQ_FREE_RPD = 100
GROQ_FREE_TPM = 8_000
GROQ_FREE_TPD = 200_000

ALLOWED_OLLAMA_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})

_RFC1918_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)

PAID_MODEL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"gemini-4-neon", re.IGNORECASE),
    re.compile(r"(^|[-_/])pro($|[-_/])", re.IGNORECASE),
    re.compile(r"(^|[-_/])ultra($|[-_/])", re.IGNORECASE),
    re.compile(r"(argon|carbon|imagen|veo|deep-research)", re.IGNORECASE),
    re.compile(r"(whisper|tts|playai)", re.IGNORECASE),
    re.compile(r"(^|[-_/])(gpt-4|gpt-5|o1|o3|o4|claude)($|[-_/])", re.IGNORECASE),
)

DEFAULT_ROOT_MODEL = "gemini-4-hydrogen"
DEFAULT_GROQ_MODEL = "groq/openai/gpt-oss-20b"
DEFAULT_OPENROUTER_MODEL = "openrouter/openrouter/free"
DEFAULT_OLLAMA_MODEL = "ollama_chat/gpt-oss:20b"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_QWEN4_MODEL = "openai/qwen4-7900xtx"
DEFAULT_QWEN4_API_BASE = "http://127.0.0.1:8080/v1"


@dataclass(frozen=True)
class TokenAndRateCaps:
    """Hard caps to keep free-tier usage within safe $0.00 quotas."""

    max_input_tokens: int = 8192
    max_output_tokens: int = 4096
    requests_per_minute: int = 15
    requests_per_day: int = 250

    def __post_init__(self) -> None:
        if self.max_input_tokens <= 0 or self.max_output_tokens <= 0:
            raise ValueError("Token caps must be positive integers.")
        if self.requests_per_minute <= 0 or self.requests_per_day <= 0:
            raise ValueError("Rate caps must be positive integers.")

    def check_token_caps(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        """Raise TokenCapExceededError if token counts exceed configured caps."""
        if input_tokens < 0 or output_tokens < 0:
            raise ValueError("Token counts cannot be negative.")
        if input_tokens > self.max_input_tokens:
            raise TokenCapExceededError(
                f"Input tokens ({input_tokens}) exceed cap ({self.max_input_tokens})."
            )
        if output_tokens > self.max_output_tokens:
            raise TokenCapExceededError(
                f"Output tokens ({output_tokens}) exceed cap ({self.max_output_tokens})."
            )


@dataclass
class RateLimiter:
    """Sliding-window rate limiter enforcing RPM and RPD caps (optionally hydrated from disk)."""

    caps: TokenAndRateCaps = field(default_factory=TokenAndRateCaps)
    _minute_window: deque[float] = field(default_factory=deque, init=False, repr=False)
    _day_window: deque[float] = field(default_factory=deque, init=False, repr=False)

    def load_timestamps(
        self,
        timestamps: Iterable[float],
        *,
        now: float | None = None,
    ) -> None:
        """Seed minute and day windows from persisted epoch timestamps."""
        ts = time.time() if now is None else now
        ordered = sorted(t for t in timestamps if t <= ts)
        self._minute_window.clear()
        self._day_window.clear()
        for entry in ordered:
            if ts - entry < 86400.0:
                self._day_window.append(entry)
            if ts - entry < 60.0:
                self._minute_window.append(entry)

    def check_and_record(self, now: float | None = None) -> None:
        """Record a request or raise RateLimitExceededError if caps would be exceeded."""
        ts = time.time() if now is None else now
        while self._minute_window and ts - self._minute_window[0] >= 60.0:
            self._minute_window.popleft()
        while self._day_window and ts - self._day_window[0] >= 86400.0:
            self._day_window.popleft()

        if len(self._minute_window) >= self.caps.requests_per_minute:
            raise RateLimitExceededError(
                f"RPM cap exceeded ({self.caps.requests_per_minute}/min)."
            )
        if len(self._day_window) >= self.caps.requests_per_day:
            raise RateLimitExceededError(
                f"RPD cap exceeded ({self.caps.requests_per_day}/day)."
            )

        self._minute_window.append(ts)
        self._day_window.append(ts)


def enforce_no_vertexai(env: Mapping[str, str] | None = None) -> None:
    """Enforce GOOGLE_GENAI_USE_VERTEXAI=FALSE so Vertex AI billing is never used."""
    source = os.environ if env is None else env
    raw = source.get("GOOGLE_GENAI_USE_VERTEXAI")
    if raw is not None and raw.strip().upper() != "FALSE":
        raise PaidModelBlockedError(
            "Vertex AI is blocked under the $0.00 policy: "
            f"GOOGLE_GENAI_USE_VERTEXAI must be FALSE (got {raw!r})."
        )
    if env is None:
        os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "FALSE"


def _is_loopback_or_rfc1918(host: str) -> bool:
    if not host:
        return False
    if host in ALLOWED_OLLAMA_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    return isinstance(ip, ipaddress.IPv4Address) and any(
        ip in network for network in _RFC1918_NETWORKS
    )


def load_qwen4_provider_manifest(
    manifest_path: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict | None:
    """Load canonical Qwen4 provider metadata without reading secrets."""
    source_env = os.environ if env is None else env
    if manifest_path is None:
        raw_root = source_env.get("QWEN4_REPO_ROOT")
        repo_root = Path(raw_root) if raw_root else Path(__file__).resolve().parents[3] / "qwen4-server-7900xtx"
        path = repo_root / "config" / "sub0_local_provider.json"
    else:
        path = manifest_path
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    models = data.get("models")
    first_model = models[0] if isinstance(models, list) and models and isinstance(models[0], dict) else {}
    return {
        "model": str(data.get("model") or first_model.get("id") or "qwen4-7900xtx"),
        "base_url": str(data.get("base_url") or DEFAULT_QWEN4_API_BASE),
        "context_window": int(first_model.get("context_window") or 32768),
        "max_output_tokens": int(first_model.get("max_output_tokens") or 8192),
        "active_profile": data.get("active_profile"),
    }


def validate_local_qwen4_endpoint(
    api_base: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Ensure QWEN4_API_BASE uses http(s) on loopback or a private RFC1918 LAN IP."""
    source = os.environ if env is None else env
    raw = source.get("QWEN4_API_BASE") if api_base is None else api_base
    candidate = (DEFAULT_QWEN4_API_BASE if raw is None else raw).strip()
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not _is_loopback_or_rfc1918(host):
        raise UntrustedProviderError(
            f"Qwen4 API base URL '{candidate}' is blocked; must use http(s) on "
            "localhost, 127.0.0.1, ::1, or a private RFC1918 LAN IP."
        )
    return candidate


def validate_ollama_base_url(base_url: str | None) -> str:
    """Ensure Ollama base URL points strictly to localhost, 127.0.0.1, or ::1."""
    candidate = (base_url or DEFAULT_OLLAMA_BASE_URL).strip()
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or host not in ALLOWED_OLLAMA_HOSTS:
        raise UntrustedProviderError(
            f"Ollama base URL '{candidate}' is blocked; host must be localhost, 127.0.0.1, or ::1."
        )
    return candidate


def _check_paid_patterns(model: str) -> None:
    for pattern in PAID_MODEL_PATTERNS:
        if pattern.search(model):
            raise PaidModelBlockedError(
                f"Model '{model}' matched paid-model denylist pattern '{pattern.pattern}'."
            )


def normalize_ollama_model(raw_model: str) -> str:
    """Normalize an Ollama model slug to use the ollama_chat/ LiteLLM prefix."""
    clean = raw_model.strip()
    if clean.startswith(("ollama/", "ollama_chat/")):
        return clean
    return f"ollama_chat/{clean}"


def is_retired_provider(identifier: str | None) -> bool:
    """Return True if a provider name, model slug, or URL refers to a retired service (e.g., GitHub Models)."""
    clean = (identifier or "").strip().lower()
    if not clean:
        return False
    if clean in RETIRED_PROVIDERS:
        return True
    if any(clean.startswith(prefix) for prefix in RETIRED_MODEL_PREFIXES):
        return True
    return "models.inference.ai.azure.com" in clean or "github_models" in clean or "github-models" in clean


def validate_model(
    model: str,
    *,
    ollama_base_url: str | None = None,
    qwen4_api_base: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Fail-closed validation for ADK and LiteLLM model identifiers."""
    enforce_no_vertexai(env)

    clean = (model or "").strip()
    if not clean:
        raise PaidModelBlockedError("Empty model identifier is not allowed.")

    if is_retired_provider(clean):
        raise UntrustedProviderError(
            f"Provider/model '{clean}' is retired (GitHub Models shut down Jul 2026) and blocked."
        )

    _check_paid_patterns(clean)

    if clean.startswith("groq/"):
        inner = clean.removeprefix("groq/")
        if inner not in FREE_GROQ_MODELS:
            raise PaidModelBlockedError(
                f"Groq model '{clean}' is not in the $0.00 allowlist."
            )
        return clean

    if clean.startswith("openrouter/"):
        if clean in {"openrouter/openrouter/free", "openrouter/free"} or clean.endswith(":free"):
            return clean
        raise PaidModelBlockedError(
            f"OpenRouter model '{clean}' must end with ':free' under the $0.00 policy."
        )

    if clean.startswith(("ollama/", "ollama_chat/")):
        validate_ollama_base_url(ollama_base_url)
        return clean

    if clean in FREE_LOCAL_QWEN4_MODELS:
        validate_local_qwen4_endpoint(qwen4_api_base, env=env)
        return clean

    gemini_name = clean
    if clean.startswith("gemini/"):
        gemini_name = clean.removeprefix("gemini/")
    elif clean.startswith("google/"):
        gemini_name = clean.removeprefix("google/")

    if gemini_name in FREE_GEMINI_MODELS:
        return clean

    raise PaidModelBlockedError(
        f"Model '{clean}' is not on the verified $0.00 allowlist."
    )


@dataclass(frozen=True)
class Sub0Config:
    """Validated $0.00 configuration for the Sub0 agent hierarchy."""

    root_model: str = DEFAULT_ROOT_MODEL
    groq_model: str = DEFAULT_GROQ_MODEL
    openrouter_model: str = DEFAULT_OPENROUTER_MODEL
    ollama_model: str | None = None
    ollama_base_url: str = DEFAULT_OLLAMA_BASE_URL
    include_ollama: bool = False
    qwen4_model: str | None = None
    qwen4_api_base: str = DEFAULT_QWEN4_API_BASE
    include_qwen4: bool = False
    caps: TokenAndRateCaps = field(default_factory=TokenAndRateCaps)


def load_config(
    *,
    dotenv_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    root_model: str | None = None,
    groq_model: str | None = None,
    openrouter_model: str | None = None,
    ollama_model: str | None = None,
    ollama_base_url: str | None = None,
    include_ollama: bool | None = None,
    qwen4_model: str | None = None,
    qwen4_api_base: str | None = None,
    include_qwen4: bool | None = None,
    caps: TokenAndRateCaps | None = None,
) -> Sub0Config:
    """Load environment variables via python-dotenv and return a validated Sub0Config."""
    if env is None:
        load_dotenv(dotenv_path=dotenv_path)
    source_env = os.environ if env is None else env
    enforce_no_vertexai(source_env)

    active_caps = caps or TokenAndRateCaps()
    resolved_root = validate_model(
        root_model or source_env.get("GEMINI_ORCHESTRATOR_MODEL") or DEFAULT_ROOT_MODEL,
        env=source_env,
    )
    resolved_groq = validate_model(
        groq_model or source_env.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL,
        env=source_env,
    )
    resolved_openrouter = validate_model(
        openrouter_model
        or source_env.get("OPENROUTER_MODEL")
        or DEFAULT_OPENROUTER_MODEL,
        env=source_env,
    )

    raw_ollama = ollama_model or source_env.get("OLLAMA_MODEL")
    should_include_ollama = (
        include_ollama if include_ollama is not None else bool(raw_ollama)
    )
    resolved_ollama_url = validate_ollama_base_url(
        ollama_base_url or source_env.get("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_BASE_URL
    )
    resolved_ollama: str | None = None
    if should_include_ollama:
        resolved_ollama = validate_model(
            normalize_ollama_model(raw_ollama or DEFAULT_OLLAMA_MODEL),
            ollama_base_url=resolved_ollama_url,
            env=source_env,
        )

    raw_qwen4_model = qwen4_model or source_env.get("QWEN4_MODEL")
    raw_qwen4_base = (
        qwen4_api_base if qwen4_api_base is not None else source_env.get("QWEN4_API_BASE")
    )
    has_qwen4_env = bool(
        raw_qwen4_model or raw_qwen4_base or source_env.get("QWEN4_API_KEY")
    )
    should_include_qwen4 = include_qwen4 if include_qwen4 is not None else has_qwen4_env
    resolved_qwen4_base = validate_local_qwen4_endpoint(raw_qwen4_base, env=source_env)
    resolved_qwen4_model: str | None = None
    if should_include_qwen4:
        resolved_qwen4_model = validate_model(
            raw_qwen4_model or DEFAULT_QWEN4_MODEL,
            qwen4_api_base=resolved_qwen4_base,
            env=source_env,
        )

    return Sub0Config(
        root_model=resolved_root,
        groq_model=resolved_groq,
        openrouter_model=resolved_openrouter,
        ollama_model=resolved_ollama,
        ollama_base_url=resolved_ollama_url,
        include_ollama=should_include_ollama,
        qwen4_model=resolved_qwen4_model,
        qwen4_api_base=resolved_qwen4_base,
        include_qwen4=should_include_qwen4,
        caps=active_caps,
    )


ROLE_CONTEXT_BUDGETS: dict[str, int] = {
    "root": 8192,
    "qwen4_local": 16384,
    "groq_fast": 4096,
    "openrouter_free": 8192,
    "ollama_local": 4096,
}

_SECTION_PRIORITIES: dict[str, int] = {
    "error": 100,
    "diff": 80,
    "code": 60,
    "instruction": 50,
    "boilerplate": 10,
}


def estimate_tokens(text: str) -> int:
    """Fast deterministic char/4 token estimate."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def trim_context_sections(
    sections: list[dict],
    *,
    role: str = "qwen4_local",
    max_tokens: int | None = None,
) -> dict:
    """Trim context sections to a per-role token budget, keeping errors & diffs first (IDEA-009)."""
    budget = int(max_tokens) if max_tokens is not None else ROLE_CONTEXT_BUDGETS.get(role, 8192)
    ordered = sorted(
        enumerate(sections),
        key=lambda item: (
            -int(item[1].get("priority", _SECTION_PRIORITIES.get(str(item[1].get("kind", "")).lower(), 20))),
            item[0],
        ),
    )
    kept_parts: list[str] = []
    used_tokens = 0
    kept_count = 0
    dropped_count = 0

    for _idx, sec in ordered:
        text = str(sec.get("text") or "")
        if not text:
            continue
        tok = estimate_tokens(text)
        if used_tokens + tok <= budget:
            kept_parts.append(text)
            used_tokens += tok
            kept_count += 1
        elif used_tokens < budget:
            remaining_chars = max(0, (budget - used_tokens) * 4 - 16)
            if remaining_chars > 0:
                kept_parts.append(text[:remaining_chars] + "\n...[trimmed]")
                used_tokens = budget
                kept_count += 1
            else:
                dropped_count += 1
        else:
            dropped_count += 1

    return {
        "text": "\n\n".join(kept_parts),
        "kept_count": kept_count,
        "dropped_count": dropped_count,
        "estimated_tokens": used_tokens,
        "budget_tokens": budget,
    }

