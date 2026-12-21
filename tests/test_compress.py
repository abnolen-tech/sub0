from __future__ import annotations

import pytest

from sub0.compress import (
    MAX_BRIEF_CHARS,
    MAX_COMPRESS_INPUT_CHARS,
    LocalCompressorUnavailableError,
    compress_with_local_qwen4,
    extract_critical_lines,
    redact_sensitive_text,
)
from sub0.config import Sub0Config


def test_redact_sensitive_text_masks_secrets_emails_and_ips() -> None:
    sample = (
        "key=AIzaSyFakeTestTokenValue1234567890\n"
        "token=sk-1234567890abcdefghij\n"
        "groq=gsk_1234567890abcdefghij\n"
        "Authorization: Bearer abcdef1234567890\n"
        "host=192.168.1.232 ts=100.94.177.25 email=person@example.com\n"
    )
    redacted, counts = redact_sensitive_text(sample)
    assert "AIzaSyFakeTestTokenValue" not in redacted
    assert "sk-1234567890abcdefghij" not in redacted
    assert "gsk_1234567890abcdefghij" not in redacted
    assert "abcdef1234567890" not in redacted
    assert "192.168.1.232" not in redacted
    assert "100.94.177.25" not in redacted
    assert "person@example.com" not in redacted
    assert counts["api_key"] >= 3
    assert counts["bearer"] == 1
    assert counts["private_ip"] == 2
    assert counts["email"] == 1


def test_compress_preserves_buried_error_line_and_redacts_token() -> None:
    lines = [f"INFO line {i}: ok processing item {i}" for i in range(1, 520)]
    lines[411] = "KeyError: 'missing_vin_field' during quote audit"
    lines[412] = "Authorization: Bearer supersecretvalue123456"
    raw = "\n".join(lines)
    assert len(raw) > 16_000
    assert len(raw) < MAX_COMPRESS_INPUT_CHARS

    cfg = Sub0Config(qwen4_model="openai/qwen4-7900xtx", include_qwen4=True)
    result = compress_with_local_qwen4(
        raw,
        cfg,
        source_label="pytest.log",
        reachable_fn=lambda _base: True,
        invoke_local_fn=lambda _prompt, _agent: "Summary: 1 failure occurred during quote audit.",
    )
    assert result.brief_chars <= MAX_BRIEF_CHARS
    assert "KeyError: 'missing_vin_field'" in result.brief
    assert "L412:" in result.brief
    assert "supersecretvalue123456" not in result.brief
    assert result.redaction_counts["bearer"] == 1
    assert result.critical_lines_count >= 1
    assert "[COMPRESS]" in result.summary_line


def test_compress_fails_closed_when_local_qwen4_offline() -> None:
    cfg = Sub0Config(qwen4_model="openai/qwen4-7900xtx", include_qwen4=True)
    with pytest.raises(LocalCompressorUnavailableError):
        compress_with_local_qwen4(
            "large input text",
            cfg,
            reachable_fn=lambda _base: False,
        )


def test_compress_rejects_oversized_input() -> None:
    cfg = Sub0Config(qwen4_model="openai/qwen4-7900xtx", include_qwen4=True)
    with pytest.raises(ValueError, match="MAX_COMPRESS_INPUT_CHARS"):
        compress_with_local_qwen4("x" * (MAX_COMPRESS_INPUT_CHARS + 1), cfg, reachable_fn=lambda _b: True)


def test_extract_critical_lines_caps_count() -> None:
    text = "\n".join(f"ERROR boom {i}" for i in range(100))
    hits = extract_critical_lines(text, max_lines=10)
    assert len(hits) == 10
    assert hits[0].startswith("L1: ERROR boom 0")
