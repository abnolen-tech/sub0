"""Council of Free Models: concurrent multi-model review highlighting disagreements."""

from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass

from sub0.config import (
    DEFAULT_GROQ_MODEL,
    DEFAULT_QWEN4_MODEL,
    DEFAULT_ROOT_MODEL,
    Sub0Config,
    enforce_no_vertexai,
    validate_model,
)
from sub0.privacy import scan_sensitivity, wrap_untrusted_data

DEFAULT_COUNCIL_MODELS: tuple[str, ...] = (
    DEFAULT_QWEN4_MODEL,
    DEFAULT_ROOT_MODEL,
    DEFAULT_GROQ_MODEL,
)
DEFAULT_COUNCIL_TIMEOUT_SEC = 45.0
MIN_QUORUM = 2

_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_WORD_RE = re.compile(r"[a-z0-9_]{3,}")


class CouncilPrivacyError(RuntimeError):
    """Raised when sensitive input blocks multi-model cloud council fan-out."""


class CouncilQuorumError(RuntimeError):
    """Raised when fewer than MIN_QUORUM models respond."""


@dataclass(frozen=True)
class ModelOpinion:
    model: str
    status: str  # "ok" | "rate_limited" | "error" | "timeout"
    text: str
    error: str = ""


@dataclass(frozen=True)
class CouncilResult:
    consensus: list[str]
    disagreements: list[str]
    responders: tuple[str, ...]
    failed_or_rate_limited: tuple[str, ...]
    opinions: tuple[ModelOpinion, ...]
    degraded: bool

    def format_markdown(self) -> str:
        lines = [
            f"## Council Result ({len(self.responders)}/{len(self.opinions)} responded"
            f"{', degraded quorum' if self.degraded else ''})",
            "",
            "### Consensus",
        ]
        if self.consensus:
            lines.extend(f"- {item}" for item in self.consensus)
        else:
            lines.append("- No clear multi-model overlap found.")
        lines.extend(["", "### Disagreements (High-Signal Review Points)"])
        if self.disagreements:
            lines.extend(f"- {item}" for item in self.disagreements)
        else:
            lines.append("- Models broadly agreed (no unique dissenting points).")
        if self.failed_or_rate_limited:
            lines.extend(["", "### Unavailable / Rate-Limited"])
            lines.extend(f"- `{item}`" for item in self.failed_or_rate_limited)
        return "\n".join(lines)


def _extract_points(text: str) -> list[str]:
    pts: list[str] = []
    for raw in (text or "").splitlines():
        line = _BULLET_PREFIX_RE.sub("", raw).strip()
        if len(line) >= 12:
            pts.append(line[:240])
    if not pts and text.strip():
        pts.append(text.strip()[:240])
    return pts[:12]


def _keywords(line: str) -> set[str]:
    return set(_WORD_RE.findall(line.lower()))


def summarize_council_opinions(opinions: Sequence[ModelOpinion]) -> tuple[list[str], list[str]]:
    """Deterministically group shared themes (consensus) vs. unique claims (disagreements)."""
    ok_ops = [op for op in opinions if op.status == "ok" and op.text.strip()]
    if not ok_ops:
        return [], []

    point_sets: list[tuple[str, list[tuple[str, set[str]]]]] = [
        (op.model, [(p, _keywords(p)) for p in _extract_points(op.text)])
        for op in ok_ops
    ]

    # Count keyword presence across distinct models to spot consensus vs. lone dissents.
    kw_models: dict[str, set[str]] = {}
    for model, pts in point_sets:
        for _p, kws in pts:
            for kw in kws:
                kw_models.setdefault(kw, set()).add(model)

    consensus: list[str] = []
    disagreements: list[str] = []
    seen_norm: Counter[str] = Counter()

    for model, pts in point_sets:
        for point, kws in pts:
            if not kws:
                continue
            shared_count = sum(1 for kw in kws if len(kw_models.get(kw, ())) >= 2)
            overlap_ratio = shared_count / len(kws)
            norm = " ".join(sorted(kws)[:6])
            if overlap_ratio >= 0.45:
                if seen_norm[norm] == 0:
                    seen_norm[norm] += 1
                    consensus.append(point)
            else:
                disagreements.append(f"[`{model}`] {point}")

    return consensus[:6], disagreements[:10]


def _default_invoke_model(model: str, prompt: str, config: Sub0Config) -> str:
    from google.adk.agents import LlmAgent
    from google.adk.models.lite_llm import LiteLlm

    from sub0.agent import build_local_qwen4_agent
    from sub0.cli import _run_live

    if model == DEFAULT_QWEN4_MODEL:
        agent = build_local_qwen4_agent(config)
    elif model == config.root_model:
        agent = LlmAgent(
            name="council_gemini",
            model=model,
            instruction="Reply with 3-6 concise bullet points focusing strictly on concrete facts, bugs, or risks.",
        )
    else:
        agent = LlmAgent(
            name="council_worker",
            model=LiteLlm(model=model, timeout=DEFAULT_COUNCIL_TIMEOUT_SEC),
            instruction="Reply with 3-6 concise bullet points focusing strictly on concrete facts, bugs, or risks.",
        )
    return asyncio.run(_run_live(prompt, agent))


def _is_rate_limited(exc: BaseException) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(code, int) and not isinstance(code, bool) and code in {429, 503}:
        return True
    msg = str(exc).lower()
    return "429" in msg or "rate limit" in msg or "resource_exhausted" in msg or "503" in msg


def run_council(
    prompt: str,
    config: Sub0Config,
    *,
    models: Sequence[str] = DEFAULT_COUNCIL_MODELS,
    source_label: str | None = None,
    caller_fn: Callable[[str, str], str] | None = None,
    timeout_sec: float = DEFAULT_COUNCIL_TIMEOUT_SEC,
    min_quorum: int = MIN_QUORUM,
) -> CouncilResult:
    """Fan out to validated $0.00 models and highlight only disagreements."""
    enforce_no_vertexai()
    validated_models = tuple(validate_model(m, qwen4_api_base=config.qwen4_api_base) for m in models)
    if len(validated_models) < min_quorum:
        raise ValueError(f"Council requires at least {min_quorum} validated models.")

    sensitivity = scan_sensitivity(prompt)
    if sensitivity.is_sensitive:
        raise CouncilPrivacyError(
            f"Sensitive pattern(s) detected ({sensitivity.format_notice()}); "
            "blocking cloud council fan-out. Use --local or --compress instead."
        )

    final_prompt = (
        wrap_untrusted_data(source_label, prompt)
        if source_label
        else prompt
    )
    invoke = caller_fn or (lambda m, p: _default_invoke_model(m, p, config))

    opinions: list[ModelOpinion] = []
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    pool = ThreadPoolExecutor(max_workers=len(validated_models))
    try:
        future_map = {pool.submit(invoke, m, final_prompt): m for m in validated_models}
        for fut, model in future_map.items():
            remaining = max(0.0, deadline - time.monotonic())
            try:
                text = fut.result(timeout=remaining)
                opinions.append(ModelOpinion(model=model, status="ok", text=str(text or "")))
            except FutureTimeout:
                fut.cancel()
                opinions.append(ModelOpinion(model=model, status="timeout", text="", error="Timed out"))
            except Exception as exc:  # noqa: BLE001
                status = "rate_limited" if _is_rate_limited(exc) else "error"
                opinions.append(ModelOpinion(model=model, status=status, text="", error=str(exc)[:180]))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    responders = tuple(op.model for op in opinions if op.status == "ok" and op.text.strip())
    failed = tuple(f"{op.model} ({op.status})" for op in opinions if op.model not in responders)
    if len(responders) < min_quorum:
        raise CouncilQuorumError(
            f"Council quorum not met ({len(responders)}/{min_quorum} responded). Failed: {', '.join(failed)}"
        )

    consensus, disagreements = summarize_council_opinions(opinions)
    return CouncilResult(
        consensus=consensus,
        disagreements=disagreements,
        responders=responders,
        failed_or_rate_limited=failed,
        opinions=tuple(opinions),
        degraded=len(responders) < len(validated_models),
    )
