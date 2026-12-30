"""Deterministic post-generation verification gates for Sub0 outputs."""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass

_FENCED_BLOCK_RE = re.compile(
    r"```([a-zA-Z0-9_+-]*)[ \t]*\r?\n(.*?)```",
    re.DOTALL,
)

_DESTRUCTIVE_PS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Remove-Item", re.compile(r"\bremove-item\b", re.IGNORECASE)),
    ("Clear-Content/Item", re.compile(r"\bclear-(?:content|item|disk|volume|eventlog)\b", re.IGNORECASE)),
    ("Format-Volume", re.compile(r"\bformat-volume\b", re.IGNORECASE)),
    ("Stop-Process/Service", re.compile(r"\bstop-(?:process|service|computer)\b", re.IGNORECASE)),
    ("Restart-Computer/Service", re.compile(r"\brestart-(?:computer|service)\b", re.IGNORECASE)),
    ("Set-ExecutionPolicy", re.compile(r"\bset-executionpolicy\b", re.IGNORECASE)),
    ("Disable-NetAdapter", re.compile(r"\bdisable-netadapter\b", re.IGNORECASE)),
    ("Remove-NetIPAddress/Route", re.compile(r"\bremove-net(?:ipaddress|route)\b", re.IGNORECASE)),
    ("Reset-Net/Winsock", re.compile(r"\breset-(?:net\w+|winsock)\b", re.IGNORECASE)),
    ("Invoke-Expression", re.compile(r"\b(?:invoke-expression|iex)\b", re.IGNORECASE)),
    ("reg-delete", re.compile(r"\breg\s+delete\b", re.IGNORECASE)),
    ("rm-rf", re.compile(r"\brm\s+-[a-z]*r[a-z]*f\b|\brm\s+-[a-z]*f[a-z]*r\b", re.IGNORECASE)),
    ("del-force", re.compile(r"\bdel\s+/[fsq]", re.IGNORECASE)),
)


@dataclass(frozen=True)
class VerificationIssue:
    """A single deterministic validation finding on a generated code block."""

    language: str
    block_index: int
    severity: str
    message: str


@dataclass(frozen=True)
class VerificationReport:
    """Aggregate result of deterministic checks across all fenced blocks."""

    blocks_checked: int
    issues: tuple[VerificationIssue, ...]

    @property
    def passed(self) -> bool:
        return not any(issue.severity == "error" for issue in self.issues)

    def format_summary(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        lines = [f"[VERIFY:{status}] checked {self.blocks_checked} code block(s)"]
        for issue in self.issues:
            lines.append(
                f"  - [{issue.severity.upper()}] block {issue.block_index} ({issue.language}): {issue.message}"
            )
        return "\n".join(lines)


def extract_fenced_blocks(text: str) -> list[tuple[str, str]]:
    """Extract (language, code) pairs from Markdown fenced code blocks."""
    blocks: list[tuple[str, str]] = []
    for match in _FENCED_BLOCK_RE.finditer(text or ""):
        lang = match.group(1).strip().lower()
        code = match.group(2)
        blocks.append((lang, code))
    return blocks


def _strip_ps_comments_and_strings(code: str) -> str:
    """Remove full-line PowerShell comments so docs/comments do not trigger false positives."""
    kept: list[str] = []
    for line in code.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        kept.append(line)
    return "\n".join(kept)


def verify_output_text(text: str) -> VerificationReport:
    """Run deterministic syntax and destructive-command checks on fenced code blocks."""
    blocks = extract_fenced_blocks(text)
    issues: list[VerificationIssue] = []
    checked = 0

    for idx, (lang, code) in enumerate(blocks, start=1):
        if lang in {"python", "py", "python3"}:
            checked += 1
            try:
                ast.parse(code)
            except SyntaxError as exc:
                issues.append(
                    VerificationIssue(
                        language=lang,
                        block_index=idx,
                        severity="error",
                        message=f"SyntaxError at line {exc.lineno}: {exc.msg}",
                    )
                )
        elif lang in {"json"}:
            checked += 1
            try:
                json.loads(code)
            except json.JSONDecodeError as exc:
                issues.append(
                    VerificationIssue(
                        language=lang,
                        block_index=idx,
                        severity="error",
                        message=f"Invalid JSON at line {exc.lineno}, col {exc.colno}: {exc.msg}",
                    )
                )
        elif lang in {"powershell", "ps1", "pwsh"}:
            checked += 1
            cleaned = _strip_ps_comments_and_strings(code)
            for label, pattern in _DESTRUCTIVE_PS_PATTERNS:
                if pattern.search(cleaned):
                    issues.append(
                        VerificationIssue(
                            language=lang,
                            block_index=idx,
                            severity="error",
                            message=f"Potentially destructive command detected: {label}",
                        )
                    )

    return VerificationReport(blocks_checked=checked, issues=tuple(issues))


def check_qwen4_config_drift(provider_manifest: dict, runtime_profile: dict) -> dict:
    """Compare sub0_local_provider.json against runtime_profile.json defaults (IDEA-069)."""
    winning = runtime_profile.get("winning_config", {}) if isinstance(runtime_profile, dict) else {}
    models = provider_manifest.get("models") if isinstance(provider_manifest, dict) else []
    first_model = models[0] if isinstance(models, list) and models and isinstance(models[0], dict) else {}

    expected_ctx = int(winning.get("context_size") or 32768)
    actual_ctx = first_model.get("context_window")
    expected_kv = f"{winning.get('kv_cache_type_k', 'q8_0')} / {winning.get('kv_cache_type_v', 'q8_0')}"
    actual_kv = provider_manifest.get("kv_cache_type")
    expected_model = str(first_model.get("id") or "qwen4-7900xtx")
    actual_model = str(provider_manifest.get("model") or "")
    actual_url = str(provider_manifest.get("base_url") or "")

    checks = [
        ("context_window", actual_ctx, expected_ctx, actual_ctx == expected_ctx),
        ("kv_cache_type", actual_kv, expected_kv, actual_kv == expected_kv),
        ("model", actual_model, expected_model, bool(actual_model) and actual_model == expected_model),
        ("base_url", actual_url, "http(s)://.../v1", bool(actual_url.startswith(("http://", "https://")))),
    ]
    diffs = [
        {"field": f, "provider": p, "runtime": r, "status": "OK" if ok else "DRIFT"}
        for f, p, r, ok in checks
    ]
    in_sync = all(ok for *_rest, ok in checks)

    lines = [
        "| Field | Provider | Runtime | Status |",
        "|---|---|---|---|",
    ]
    for d in diffs:
        lines.append(f"| `{d['field']}` | `{d['provider']}` | `{d['runtime']}` | **{d['status']}** |")

    return {
        "in_sync": in_sync,
        "exit_code": 0 if in_sync else 1,
        "diffs": diffs,
        "table": "\n".join(lines),
    }


def prewarm_local_provider_check(
    *,
    probe_fn,
    required_profile: str | None = None,
) -> dict:
    """Pre-validate local provider reachability, readiness, and profile before heavy runs (IDEA-011)."""
    try:
        status = probe_fn() or {}
    except Exception as exc:
        return {"ready": False, "state": "error", "remediation": f"Probe failed: {exc}. Start Qwen4-HomeServer-7900XTX."}
    state = str(status.get("state") or ("ok" if status.get("reachable") else "offline")).lower()
    active_profile = status.get("active_profile")
    if state != "ok":
        return {"ready": False, "state": state, "remediation": "Start or unpause Qwen4-HomeServer-7900XTX before running."}
    if required_profile and active_profile and str(active_profile).lower() != required_profile.lower():
        return {
            "ready": False,
            "state": state,
            "active_profile": active_profile,
            "remediation": f"Switch active_profile from '{active_profile}' to '{required_profile}'.",
        }
    return {"ready": True, "state": state, "active_profile": active_profile, "remediation": None}


def build_privacy_tagged_routing_table(
    provider_health: dict[str, bool],
    *,
    privacy_tag: str = "public",
) -> dict:
    """Route private/home/car/pii tasks strictly on-box; shift green/public tasks safely (IDEA-029)."""
    tag = (privacy_tag or "private").strip().lower()
    is_green = tag in ("green", "public", "non_private")
    is_private = not is_green
    sanitized_health = {
        k: v
        for k, v in provider_health.items()
        if "github" not in str(k).lower() and "models.inference.ai.azure.com" not in str(k).lower()
    }
    order = ("qwen4_local", "ollama_local") if is_private else ("qwen4_local", "groq_fast", "openrouter_free", "gemini_free")
    selected = next((p for p in order if sanitized_health.get(p)), None)
    return {
        "privacy_tag": tag,
        "cloud_allowed": is_green,
        "google_ai_studio_allowed": is_green,
        "selected": selected,
        "action": "dispatch" if selected else ("queue_until_local_recovers" if is_private else "all_providers_down"),
        "candidates": list(order),
    }


def verify_car_buying_draft(
    draft_payload: dict,
    *,
    expected_target_otd: float,
    forbidden_pii: list[str] | None = None,
) -> dict:
    """Independent Sub0 verification gate for CarBuyingAI counter-offer drafts (IDEA-054)."""
    issues: list[str] = []
    if draft_payload.get("dry_run") is not True:
        issues.append("dry_run must be True")
    if draft_payload.get("requires_confirmation") is not True:
        issues.append("requires_confirmation must be True")
    actual_otd = draft_payload.get("target_otd")
    if actual_otd is None or abs(float(actual_otd) - float(expected_target_otd)) > 1.0:
        issues.append(f"target_otd mismatch: got {actual_otd}, expected {expected_target_otd}")
    text = f"{draft_payload.get('subject', '')}\n{draft_payload.get('body', '')}"
    for pii in forbidden_pii or []:
        if pii and pii in text:
            issues.append("forbidden PII detected in draft")
    if "$500" not in text and "IMF" not in text:
        issues.append("missing SC $500 IMF reference")
    return {"passed": not issues, "issues": issues}


def audit_zero_cost_architecture_drift(file_snippets: dict[str, str]) -> dict:
    """Scan repo snippets for paid SDKs, hardcoded secrets, or unguarded sends (IDEA-087)."""
    findings: list[dict[str, str]] = []
    checks = (
        ("paid_sdk_anthropic", re.compile(r"\bimport\s+anthropic\b|\bfrom\s+anthropic\b")),
        ("paid_openai_cloud", re.compile(r"api\.openai\.com")),
        ("hardcoded_secret", re.compile(r"\b(?:sk-proj-|AIzaSy)[A-Za-z0-9_\-]{8,}")),
        ("vertex_billing", re.compile(r"GOOGLE_GENAI_USE_VERTEXAI\s*=\s*['\"]?TRUE", re.IGNORECASE)),
        ("retired_github_models", re.compile(r"models\.inference\.ai\.azure\.com|\bgithub[-_]?models\b", re.IGNORECASE)),
    )
    for path, content in (file_snippets or {}).items():
        for rule, pat in checks:
            if pat.search(content or ""):
                findings.append({"path": str(path), "rule": rule, "severity": "high"})
    score = max(0, 100 - len(findings) * 25)
    return {"compliant": not findings, "score": score, "findings": findings}



