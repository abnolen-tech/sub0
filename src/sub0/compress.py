"""Local Context Compressor Proxy for Sub0 ($0.00 local pre-filter before cloud)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from sub0.agent import build_local_qwen4_agent, is_qwen4_reachable, qwen4_health_url
from sub0.config import (
    DEFAULT_QWEN4_MODEL,
    Sub0Config,
    enforce_no_vertexai,
    validate_local_qwen4_endpoint,
)
from sub0.privacy import wrap_untrusted_data

MAX_COMPRESS_INPUT_CHARS = 64_000
MAX_BRIEF_CHARS = 8_000
MAX_CRITICAL_LINES = 30
MAX_CRITICAL_LINE_CHARS = 240

_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)",
)
_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]{10,}")
_API_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|gsk_[A-Za-z0-9]{16,}|"
    r"ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)(\b(?:api[_-]?key|secret|password|access[_-]?token|auth[_-]?token)\s*[:=]\s*['\"]?)"
    r"(?!\s*$|your[_-]|dummy|example|changeme|placeholder|test[-_]|<|\[REDACTED)[^\s'\"]{8,}"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PRIVATE_OR_TS_IP_RE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}|"
    r"100\.(?:6[4-9]|[7-9]\d|1[0-1]\d|12[0-7])\.\d{1,3}\.\d{1,3})\b"
)

_CRITICAL_LINE_RE = re.compile(
    r"(?:\b(?:FAIL|FAILED|ERROR|Exception|Traceback|fatal:|KeyError|ValueError|"
    r"TypeError|AssertionError|RuntimeError|SyntaxError)\b|EXIT_CODE=\d+)",
    re.IGNORECASE,
)


class LocalCompressorUnavailableError(RuntimeError):
    """Raised when local Qwen4 is offline; fails closed rather than sending raw data to cloud."""


@dataclass(frozen=True)
class CompressionResult:
    brief: str
    raw_chars: int
    brief_chars: int
    ratio: float
    redaction_counts: dict[str, int]
    critical_lines_count: int
    model: str

    @property
    def summary_line(self) -> str:
        pct = round((1.0 - self.ratio) * 100.0, 1) if self.raw_chars > 0 else 0.0
        red_txt = (
            ", ".join(f"{k}={v}" for k, v in sorted(self.redaction_counts.items()))
            if self.redaction_counts
            else "none"
        )
        return (
            f"[COMPRESS] raw={self.raw_chars}c -> brief={self.brief_chars}c "
            f"({pct}% smaller) | critical_lines={self.critical_lines_count} | "
            f"redacted={red_txt} | model={self.model}"
        )


def redact_sensitive_text(text: str) -> tuple[str, dict[str, int]]:
    """Deterministically redact secrets, tokens, emails, and private/Tailscale IPs."""
    if not text:
        return "", {}
    counts: dict[str, int] = {}
    out = text

    def _sub(label: str, pattern: re.Pattern[str], repl: str | Callable[[re.Match[str]], str]) -> None:
        nonlocal out
        out, n = pattern.subn(repl, out)
        if n > 0:
            counts[label] = counts.get(label, 0) + n

    _sub("private_key", _PRIVATE_KEY_BLOCK_RE, "[REDACTED_PRIVATE_KEY]")
    _sub("bearer", _BEARER_RE, r"\1[REDACTED]")
    _sub("api_key", _API_KEY_RE, "[REDACTED_KEY]")
    _sub("secret_assignment", _SECRET_ASSIGN_RE, r"\1[REDACTED]")
    _sub("email", _EMAIL_RE, "[REDACTED_EMAIL]")
    _sub("private_ip", _PRIVATE_OR_TS_IP_RE, "[REDACTED_IP]")
    return out, counts


def extract_critical_lines(
    redacted_text: str,
    *,
    max_lines: int = MAX_CRITICAL_LINES,
) -> list[str]:
    """Capture exact 1-based line numbers and verbatim critical/error lines."""
    hits: list[str] = []
    for idx, line in enumerate(redacted_text.splitlines(), start=1):
        if _CRITICAL_LINE_RE.search(line):
            clipped = line.strip()[:MAX_CRITICAL_LINE_CHARS]
            hits.append(f"L{idx}: {clipped}")
            if len(hits) >= max_lines:
                break
    return hits


def _build_compressor_prompt(source_label: str, redacted_text: str, critical_lines: list[str]) -> str:
    fenced = wrap_untrusted_data(source_label, redacted_text)
    critical_block = "\n".join(critical_lines) if critical_lines else "(none detected)"
    return (
        "Compress the following redacted technical input into a razor-sharp brief under 1,500 tokens.\n"
        "Include: (1) 3-bullet summary, (2) exact root causes or findings with line numbers, "
        "(3) concrete next actions. Do NOT invent details or omit errors.\n\n"
        f"Critical lines pre-extracted:\n{critical_block}\n\n"
        f"{fenced}"
    )


def _ensure_critical_lines_preserved(
    llm_brief: str,
    critical_lines: list[str],
    *,
    max_chars: int = MAX_BRIEF_CHARS,
) -> str:
    cleaned = llm_brief.strip()
    if critical_lines:
        missing = [line for line in critical_lines if line.split(": ", 1)[-1][:40] not in cleaned]
        if missing:
            appendix = "\n\n### Verbatim Critical Lines\n" + "\n".join(f"- `{m}`" for m in missing)
            if len(cleaned) + len(appendix) <= max_chars:
                cleaned = cleaned + appendix
            else:
                keep = max(0, max_chars - len(appendix) - 20)
                cleaned = cleaned[:keep].rstrip() + "\n...(truncated)..." + appendix
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 18].rstrip() + "\n...(truncated)..."
    return cleaned


def compress_with_local_qwen4(
    raw_text: str,
    config: Sub0Config,
    *,
    source_label: str = "stdin",
    invoke_local_fn: Callable[[str, object], str] | None = None,
    reachable_fn: Callable[[str], bool] | None = None,
    max_brief_chars: int = MAX_BRIEF_CHARS,
) -> CompressionResult:
    """Redact and compress large input locally via Qwen4-7900XTX; fail closed if offline."""
    enforce_no_vertexai()
    if len(raw_text) > MAX_COMPRESS_INPUT_CHARS:
        raise ValueError(
            f"Input length {len(raw_text)} exceeds MAX_COMPRESS_INPUT_CHARS={MAX_COMPRESS_INPUT_CHARS}."
        )
    validated_base = validate_local_qwen4_endpoint(config.qwen4_api_base)
    health_url = qwen4_health_url(validated_base)
    local_model = config.qwen4_model or DEFAULT_QWEN4_MODEL

    probe = reachable_fn or (lambda base: is_qwen4_reachable(base, timeout=2.0))
    if not probe(validated_base):
        raise LocalCompressorUnavailableError(
            f"Local Qwen4 compressor unreachable at {health_url}. "
            "Refusing to send raw large input to cloud."
        )

    redacted_text, counts = redact_sensitive_text(raw_text)
    critical_lines = extract_critical_lines(redacted_text)
    prompt = _build_compressor_prompt(source_label, redacted_text, critical_lines)

    if invoke_local_fn is not None:
        raw_brief = invoke_local_fn(prompt, None)
    else:
        import asyncio
        from sub0.cli import _run_live

        local_agent = build_local_qwen4_agent(config)
        raw_brief = asyncio.run(_run_live(prompt, local_agent))

    # Re-redact LLM output defensively in case it echoed anything unexpected.
    safe_brief, extra_counts = redact_sensitive_text(raw_brief)
    for k, v in extra_counts.items():
        counts[k] = counts.get(k, 0) + v

    final_brief = _ensure_critical_lines_preserved(
        safe_brief,
        critical_lines,
        max_chars=max_brief_chars,
    )
    ratio = (len(final_brief) / len(raw_text)) if raw_text else 0.0
    return CompressionResult(
        brief=final_brief,
        raw_chars=len(raw_text),
        brief_chars=len(final_brief),
        ratio=round(ratio, 4),
        redaction_counts=counts,
        critical_lines_count=len(critical_lines),
        model=local_model,
    )
