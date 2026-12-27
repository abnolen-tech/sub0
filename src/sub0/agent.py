"""Google ADK agent hierarchy for Sub0 ($0.00 multi-model orchestrator)."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from google.adk.agents import LlmAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools.agent_tool import AgentTool

from sub0.config import (
    DEFAULT_QWEN4_MODEL,
    Sub0Config,
    TokenAndRateCaps,
    enforce_no_vertexai,
    load_config,
    validate_local_qwen4_endpoint,
    validate_model,
)

DEFAULT_WORKER_TIMEOUT_SECONDS = 60
DEFAULT_WORKER_NUM_RETRIES = 1
QWEN4_WORKER_TIMEOUT_SECONDS = 120.0
QWEN4_HEALTH_TIMEOUT_SECONDS = 0.5
OLLAMA_PREFLIGHT_TIMEOUT_SECONDS = 1.5
LOOPBACK_NO_PROXY_HOSTS = ("127.0.0.1", "localhost", "::1")

VALID_TASKS: tuple[str, ...] = ("general", "code-review", "csv-compare")

_TASK_INSTRUCTIONS: dict[str, str] = {
    "general": (
        "You are Sub0, the central zero-cost orchestrator. Plan tasks and route heavy "
        "coding, long-context analysis, and private local-file tasks to qwen4_local_worker "
        "first (when registered) before cloud fallbacks; delegate low-latency "
        "drafting/summarization to groq_fast_worker, deeper cloud reasoning/coding fallback "
        "to openrouter_free_worker, or offline tasks to ollama_local_worker (when available)."
    ),
    "code-review": (
        "You are Sub0 in code-review mode. Route heavy coding, long-context, and private "
        "local-file review tasks to qwen4_local_worker first (when registered) before cloud "
        "fallbacks (openrouter_free_worker for deep bug detection/refactoring, "
        "groq_fast_worker for concise executive summaries). Report exact bugs and fixes."
    ),
    "csv-compare": (
        "You are Sub0 in csv-compare mode. Route private local-file and long-context "
        "tabular analysis to qwen4_local_worker first (when registered) before cloud "
        "fallbacks (openrouter_free_worker for structured comparison and groq_fast_worker "
        "for fast markdown table formatting and key takeaways)."
    ),
}


def qwen4_health_url(api_base: str | None = None, *, env: Mapping[str, str] | None = None) -> str:
    """Return the validated /health URL corresponding to QWEN4_API_BASE."""
    validated_base = validate_local_qwen4_endpoint(api_base, env=env)
    parsed = urlparse(validated_base)
    return f"{parsed.scheme}://{parsed.netloc}/health"


def read_qwen4_pause_lease(
    sentinel_paths: Iterable[Path] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Read shared .qwen4_paused lease files so Sub0 drains cleanly during GPU maintenance."""
    source_env = os.environ if env is None else env
    if sentinel_paths is None:
        raw_root = source_env.get("QWEN4_REPO_ROOT")
        if not raw_root and "PYTEST_CURRENT_TEST" in os.environ:
            return {"paused": False, "expired": False, "format": None}
        repo_root = Path(raw_root) if raw_root else Path(__file__).resolve().parents[3] / "qwen4-server-7900xtx"
        candidates: tuple[Path, ...] = (repo_root / ".qwen4_paused", repo_root.parent / ".qwen4_paused")
    else:
        candidates = tuple(sentinel_paths)
    now = datetime.now(timezone.utc) if now_utc is None else now_utc
    for path in candidates:
        if not path.is_file():
            continue
        raw = path.read_text(encoding="utf-8-sig", errors="replace").strip()
        if raw.startswith("{"):
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                return {"paused": True, "expired": False, "format": "legacy_text", "reason": raw, "path": str(path)}
            if isinstance(payload, dict):
                expires_raw = payload.get("expires_at_utc")
                expired = False
                if isinstance(expires_raw, str) and expires_raw.strip():
                    try:
                        exp_dt = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
                        if exp_dt.tzinfo is None:
                            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                        expired = now >= exp_dt
                    except ValueError:
                        expired = False
                if not expired:
                    return {
                        "paused": True,
                        "expired": False,
                        "format": "json_lease",
                        "owner": payload.get("owner"),
                        "reason": payload.get("reason"),
                        "expires_at_utc": expires_raw,
                        "drain_seconds": int(payload.get("drain_seconds") or 0),
                        "path": str(path),
                    }
                continue
        return {"paused": True, "expired": False, "format": "legacy_text", "reason": raw or "paused", "path": str(path)}
    return {"paused": False, "expired": False, "format": None}


def fetch_qwen4_vram_telemetry(
    dashboard_status_url: str | None = None,
    *,
    api_key: str | None = None,
    timeout: float = 1.5,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Fetch live RX 7900 XTX VRAM headroom and routing_telemetry from :8081/api/status."""
    source_env = os.environ if env is None else env
    if dashboard_status_url is None:
        base = validate_local_qwen4_endpoint(None, env=source_env)
        parsed = urlparse(base)
        host = parsed.hostname or "127.0.0.1"
        url = f"http://{host}:8081/api/status"
    else:
        parsed = urlparse(dashboard_status_url)
        validate_local_qwen4_endpoint(f"{parsed.scheme}://{parsed.netloc}", env=source_env)
        url = dashboard_status_url
    key = source_env.get("QWEN4_API_KEY", "") if api_key is None else api_key
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        resp = httpx.get(url, headers=headers, timeout=timeout, trust_env=False)
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None
    except (httpx.HTTPError, ValueError):
        return None


def should_route_to_qwen4(
    telemetry: dict[str, Any] | None,
    *,
    sensitive: bool = False,
    min_free_vram_mib: float = 1500.0,
) -> tuple[bool, str]:
    """Decide whether to route a prompt to local Qwen4 based on live VRAM headroom."""
    if sensitive:
        return True, "sensitive_local_only"
    if not telemetry:
        return True, "no_telemetry_default_local"
    pause_lease = telemetry.get("pause_lease")
    if isinstance(pause_lease, dict) and pause_lease.get("paused"):
        return False, "paused_lease"
    rt = telemetry.get("routing_telemetry")
    if isinstance(rt, dict):
        free_mib = rt.get("vram_free_mib")
        if isinstance(free_mib, (int, float)) and float(free_mib) < float(min_free_vram_mib):
            return False, "low_vram_headroom"
        rec = rt.get("routing_recommendation")
        if rec == "offload_cloud":
            return False, "offload_cloud"
        if rec == "throttle":
            return True, "throttle_serial"
    return True, "local_ok"


def is_qwen4_reachable(
    api_base: str | None = None,
    *,
    timeout: float = QWEN4_HEALTH_TIMEOUT_SECONDS,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True if the local Qwen4 /health endpoint responds with HTTP 200 within timeout."""
    if read_qwen4_pause_lease(env=env).get("paused"):
        return False
    health_url = qwen4_health_url(api_base, env=env)
    try:
        response = httpx.get(health_url, timeout=timeout, trust_env=False)
        return response.status_code == 200
    except httpx.HTTPError:
        return False


def create_qwen4_local_worker(
    config: Sub0Config | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> LlmAgent:
    """Build the validated zero-cost qwen4_local_worker LlmAgent."""
    source_env = os.environ if env is None else env
    enforce_no_vertexai(source_env)
    cfg = config or load_config(env=source_env, include_qwen4=True)
    validated_qwen4_base = validate_local_qwen4_endpoint(
        cfg.qwen4_api_base,
        env=source_env,
    )
    resolved_model = validate_model(
        cfg.qwen4_model or DEFAULT_QWEN4_MODEL,
        qwen4_api_base=validated_qwen4_base,
        env=source_env,
    )
    qwen4_host = urlparse(validated_qwen4_base).hostname or ""
    if isinstance(source_env, MutableMapping):
        ensure_loopback_no_proxy(
            source_env,
            extra_hosts=(qwen4_host,) if qwen4_host else (),
        )
    return LlmAgent(
        name="qwen4_local_worker",
        model=LiteLlm(
            model=resolved_model,
            api_base=validated_qwen4_base,
            api_key=source_env.get("QWEN4_API_KEY", ""),
            timeout=QWEN4_WORKER_TIMEOUT_SECONDS,
        ),
        description=(
            "Single zero-cost local Qwen4-35B-A3B worker on RX 7900 XTX for heavy "
            "coding, long-context, and private local-file tasks before cloud fallbacks."
        ),
        instruction=(
            "You are qwen4_local_worker running locally at $0.00 on the private "
            "RX 7900 XTX server. Handle heavy coding, long-context, and private "
            "local-file tasks thoroughly and accurately."
        ),
    )


def build_local_qwen4_agent(
    config: Sub0Config | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> LlmAgent:
    """Build a standalone local qwen4_local_worker runner without cloud calls."""
    return create_qwen4_local_worker(config, env=env)


def build_local_ollama_agent(
    config: Sub0Config | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> LlmAgent:
    """Build a standalone local ollama_local_worker runner without cloud calls."""
    source_env = os.environ if env is None else env
    enforce_no_vertexai(source_env)
    cfg = config or load_config(env=source_env, include_ollama=True)
    if isinstance(source_env, MutableMapping):
        ensure_loopback_no_proxy(source_env)
    resolved_model = validate_model(
        cfg.ollama_model or "ollama_chat/gpt-oss:20b",
        ollama_base_url=cfg.ollama_base_url,
        env=source_env,
    )
    return LlmAgent(
        name="ollama_local_worker",
        model=LiteLlm(
            model=resolved_model,
            api_base=cfg.ollama_base_url,
            timeout=DEFAULT_WORKER_TIMEOUT_SECONDS,
        ),
        description="100% local, offline $0.00 Ollama worker on loopback.",
        instruction=(
            "You are a local offline worker running on Ollama. "
            "Assist with privacy-sensitive or offline tasks. "
            "Respond directly with plain text or markdown."
        ),
    )


def build_groq_fallback_agent(
    config: Sub0Config | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> LlmAgent:
    """Build a standalone zero-cost Groq fallback worker."""
    source_env = os.environ if env is None else env
    enforce_no_vertexai(source_env)
    cfg = config or load_config(env=source_env)
    return LlmAgent(
        name="groq_fast_worker",
        model=LiteLlm(
            model=cfg.groq_model,
            timeout=DEFAULT_WORKER_TIMEOUT_SECONDS,
            num_retries=DEFAULT_WORKER_NUM_RETRIES,
        ),
        description="Fast $0.00 Groq fallback worker for low-latency text generation.",
        instruction=(
            "You are a fast zero-cost worker running on Groq's free tier. "
            "Provide concise, accurate responses."
        ),
    )


def is_ollama_reachable(
    base_url: str,
    *,
    timeout: float = OLLAMA_PREFLIGHT_TIMEOUT_SECONDS,
) -> bool:
    """Return True if local Ollama responds on its loopback endpoint within timeout."""
    probe_url = f"{base_url.rstrip('/')}/api/tags"
    try:
        response = httpx.get(probe_url, timeout=timeout, trust_env=False)
        return response.status_code < 500
    except httpx.HTTPError:
        return False


def ensure_loopback_no_proxy(
    env: MutableMapping[str, str] | None = None,
    *,
    extra_hosts: Iterable[str] = (),
) -> str:
    """Ensure NO_PROXY and no_proxy include loopback and extra local hosts without duplicates."""
    target_env: MutableMapping[str, str] = os.environ if env is None else env
    merged: list[str] = []
    seen: set[str] = set()

    for key in ("NO_PROXY", "no_proxy"):
        raw = target_env.get(key, "")
        for item in raw.split(","):
            entry = item.strip()
            if entry and entry not in seen:
                seen.add(entry)
                merged.append(entry)

    for host in (*LOOPBACK_NO_PROXY_HOSTS, *extra_hosts):
        clean_host = host.strip()
        if clean_host and clean_host not in seen:
            seen.add(clean_host)
            merged.append(clean_host)

    value = ",".join(merged)
    target_env["NO_PROXY"] = value
    target_env["no_proxy"] = value
    return value


def build_agent_tree(
    config: Sub0Config | None = None,
    *,
    task: str = "general",
    env: Mapping[str, str] | None = None,
    check_ollama: bool = True,
    ollama_probe: Callable[[str], bool] | None = None,
    use_agent_tools: bool = False,
) -> LlmAgent:
    """Build and validate the Sub0 ADK root agent and its $0.00 LiteLlm sub-agents."""
    if task not in _TASK_INSTRUCTIONS:
        raise ValueError(f"Unsupported task '{task}'; expected one of {VALID_TASKS}.")
    cfg = config or load_config(env=env)
    source_env = os.environ if env is None else env
    enforce_no_vertexai(source_env)

    groq_agent = LlmAgent(
        name="groq_fast_worker",
        model=LiteLlm(
            model=cfg.groq_model,
            timeout=DEFAULT_WORKER_TIMEOUT_SECONDS,
            num_retries=DEFAULT_WORKER_NUM_RETRIES,
        ),
        description="Fast $0.00 Groq worker for low-latency text generation and drafting.",
        instruction=(
            "You are a fast zero-cost worker running on Groq's free tier. "
            "Provide concise, accurate responses."
        ),
    )

    openrouter_agent = LlmAgent(
        name="openrouter_free_worker",
        model=LiteLlm(
            model=cfg.openrouter_model,
            timeout=DEFAULT_WORKER_TIMEOUT_SECONDS,
            num_retries=DEFAULT_WORKER_NUM_RETRIES,
        ),
        description="Zero-cost OpenRouter ':free' worker for coding and reasoning tasks.",
        instruction=(
            "You are a zero-cost worker running on an OpenRouter ':free' model. "
            "Provide clear, well-structured technical responses."
        ),
    )

    sub_agents: list[LlmAgent] = []
    tools: list[AgentTool] = []

    if cfg.include_qwen4 and cfg.qwen4_model:
        qwen4_worker = create_qwen4_local_worker(cfg, env=source_env)
        if use_agent_tools:
            tools.append(AgentTool(agent=qwen4_worker))
        else:
            sub_agents.append(qwen4_worker)

    if use_agent_tools:
        tools.append(AgentTool(agent=groq_agent))
        tools.append(AgentTool(agent=openrouter_agent))
    else:
        sub_agents.extend([groq_agent, openrouter_agent])

    if cfg.include_ollama and cfg.ollama_model:
        if isinstance(source_env, MutableMapping):
            ensure_loopback_no_proxy(source_env)
        probe = ollama_probe or is_ollama_reachable
        reachable = True if not check_ollama else probe(cfg.ollama_base_url)
        if reachable:
            ollama_agent = LlmAgent(
                name="ollama_local_worker",
                model=LiteLlm(
                    model=cfg.ollama_model,
                    api_base=cfg.ollama_base_url,
                    timeout=DEFAULT_WORKER_TIMEOUT_SECONDS,
                ),
                description="100% local, offline $0.00 Ollama worker on loopback.",
                instruction=(
                    "You are a local offline worker running on Ollama. "
                    "Assist with privacy-sensitive or offline tasks. "
                    "Respond directly with plain text or markdown."
                ),
            )
            tools.append(AgentTool(agent=ollama_agent))
        else:
            print(
                f"[ollama] Local Ollama unreachable at {cfg.ollama_base_url}; "
                "falling back to free cloud workers.",
                file=sys.stderr,
            )

    return LlmAgent(
        name="sub0_orchestrator",
        model=cfg.root_model,
        description="Central $0.00 ADK planner delegating to verified free-tier sub-agents.",
        instruction=_TASK_INSTRUCTIONS[task],
        sub_agents=sub_agents,
        tools=tools,
    )


def describe_agent_tree(
    root_agent: LlmAgent,
    *,
    caps: TokenAndRateCaps | None = None,
) -> dict[str, Any]:
    """Return a JSON-serializable summary of the validated Sub0 ADK agent tree."""
    active_caps = caps or TokenAndRateCaps()

    sub_agents_summary: list[dict[str, str]] = []
    for sub in root_agent.sub_agents:
        model_obj = getattr(sub, "model", "")
        model_name = getattr(model_obj, "model", str(model_obj))
        sub_agents_summary.append(
            {
                "name": sub.name,
                "model": model_name,
                "description": sub.description or "",
            }
        )

    local_tools_summary: list[dict[str, str]] = []
    for tool in getattr(root_agent, "tools", ()) or ():
        agent = getattr(tool, "agent", None)
        if agent is None:
            continue
        model_obj = getattr(agent, "model", "")
        model_name = getattr(model_obj, "model", str(model_obj))
        local_tools_summary.append(
            {
                "name": agent.name,
                "model": model_name,
                "description": agent.description or "",
            }
        )

    root_model_obj = getattr(root_agent, "model", "")
    root_model_name = getattr(root_model_obj, "model", str(root_model_obj))

    return {
        "root_agent": {
            "name": root_agent.name,
            "model": root_model_name,
        },
        "sub_agents": sub_agents_summary,
        "local_tools": local_tools_summary,
        "google_genai_use_vertexai": os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "FALSE"),
        "caps": {
            "max_input_tokens": active_caps.max_input_tokens,
            "max_output_tokens": active_caps.max_output_tokens,
            "requests_per_minute": active_caps.requests_per_minute,
            "requests_per_day": active_caps.requests_per_day,
        },
    }


def classify_tool_failure(exc: Exception | str) -> str:
    """Classify local model tool-call failures for fast-fail retry routing (IDEA-010)."""
    msg = str(exc).lower()
    if any(k in msg for k in ("connection refused", "winerror 10061", "connecterror")):
        return "connection_refused"
    if any(k in msg for k in ("jsondecodeerror", "invalid json", "malformed json", "expecting value")):
        return "malformed_json"
    if any(k in msg for k in ("timeout", "timed out")):
        return "timeout"
    if any(k in msg for k in ("429", "rate limit", "too many requests")):
        return "rate_limited"
    return "unrecoverable"


class ToolRetryPolicy:
    """Capped exponential backoff policy for local tool calls."""

    def __init__(
        self,
        *,
        max_retries: int = 2,
        base_delay_sec: float = 0.5,
        max_delay_sec: float = 4.0,
        retryable_classes: frozenset[str] = frozenset({"timeout", "rate_limited", "malformed_json"}),
    ) -> None:
        self.max_retries = max(0, int(max_retries))
        self.base_delay_sec = max(0.0, float(base_delay_sec))
        self.max_delay_sec = max(self.base_delay_sec, float(max_delay_sec))
        self.retryable_classes = retryable_classes


def run_with_fast_fail_retry(
    fn: Callable[[], Any],
    *,
    policy: ToolRetryPolicy | None = None,
    sleep_fn: Callable[[float], None] = lambda _s: None,
) -> dict[str, Any]:
    """Execute fn with failure classification and capped exponential backoff (IDEA-010)."""
    pol = policy if policy is not None else ToolRetryPolicy()
    attempts = 0
    last_class: str | None = None
    last_error: str | None = None

    while attempts <= pol.max_retries:
        attempts += 1
        try:
            return {
                "ok": True,
                "result": fn(),
                "attempts": attempts,
                "failure_class": None,
                "aborted_early": False,
                "error": None,
            }
        except Exception as exc:
            last_class = classify_tool_failure(exc)
            last_error = str(exc)
            if last_class not in pol.retryable_classes:
                return {
                    "ok": False,
                    "result": None,
                    "attempts": attempts,
                    "failure_class": last_class,
                    "aborted_early": True,
                    "error": last_error,
                }
            if attempts <= pol.max_retries:
                delay = min(pol.max_delay_sec, pol.base_delay_sec * (2 ** (attempts - 1)))
                sleep_fn(delay)

    return {
        "ok": False,
        "result": None,
        "attempts": attempts,
        "failure_class": last_class,
        "aborted_early": False,
        "error": last_error,
    }


class ComplexityAwareRouter:
    """Routes tasks across zero-cost providers by complexity with accuracy tracking (IDEA-027)."""

    CATEGORY_TARGETS: dict[str, str] = {
        "lightweight_extraction": "groq_fast_worker",
        "structured_code_json": "qwen4_local_worker",
        "deep_reasoning": "gemini_root_or_qwen4",
    }

    def __init__(self, classifier_fn: Callable[[str], str] | None = None) -> None:
        self._classifier_fn = classifier_fn
        self._stats: dict[str, list[int]] = {
            cat: [0, 0] for cat in self.CATEGORY_TARGETS
        }

    def classify(self, task_text: str) -> str:
        if self._classifier_fn is not None:
            try:
                cand = str(self._classifier_fn(task_text) or "").strip().lower()
                if cand in self.CATEGORY_TARGETS:
                    return cand
            except Exception:
                pass
        low = (task_text or "").lower()
        if any(k in low for k in ("architect", "prove", "multi-repo", "security audit", "root cause")):
            return "deep_reasoning"
        if any(k in low for k in ("json", "schema", "pytest", "refactor", "code", "diff", "python", "kotlin")):
            return "structured_code_json"
        return "lightweight_extraction"

    def route(self, task_text: str) -> dict[str, str]:
        cat = self.classify(task_text)
        return {"category": cat, "target_worker": self.CATEGORY_TARGETS[cat]}

    def record_outcome(self, category: str, success: bool) -> None:
        bucket = self._stats.setdefault(category, [0, 0])
        bucket[1] += 1
        if success:
            bucket[0] += 1

    def accuracy_report(self) -> dict[str, dict[str, float | int]]:
        report: dict[str, dict[str, float | int]] = {}
        for cat, (wins, total) in self._stats.items():
            report[cat] = {
                "wins": wins,
                "total": total,
                "accuracy": round(wins / total, 3) if total > 0 else 0.0,
            }
        return report


def run_local_draft_cloud_verify(
    prompt: str,
    *,
    local_draft_fn: Callable[[str], str],
    cloud_verify_fn: Callable[[str], dict[str, Any]],
    max_digest_chars: int = 1200,
) -> dict[str, Any]:
    """Draft locally on Qwen4 at $0.00, then send a compact digest for verification (IDEA-089)."""
    draft = str(local_draft_fn(prompt) or "")
    lines = [ln.strip() for ln in draft.splitlines() if ln.strip()]
    digest = "\n".join(lines)
    if len(digest) > max_digest_chars:
        digest = digest[: max(0, max_digest_chars - 14)] + "\n...[digest]"
    verification = cloud_verify_fn(digest)
    draft_len = max(1, len(draft))
    ratio = round(len(digest) / draft_len, 3)
    verified = bool(verification.get("verified", verification.get("ok", False))) if isinstance(verification, dict) else False
    return {
        "draft": draft,
        "digest": digest,
        "digest_chars": len(digest),
        "compression_ratio": ratio,
        "verification": verification,
        "verified": verified,
        "cost_usd": 0.0,
    }


def run_multi_variant_resume_factory(
    variants: list[dict[str, Any]],
    *,
    tailor_fn: Callable[[dict[str, Any]], dict[str, Any]],
    verify_fn: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Generate & ATS-verify role-specific resume variants, halting cleanly on failure (IDEA-047)."""
    passed_variants: list[dict[str, Any]] = []
    failed_variants: list[dict[str, Any]] = []
    halted = False
    for v in variants or []:
        built = tailor_fn(v)
        check = verify_fn(built)
        if check.get("passed"):
            passed_variants.append({"variant": v.get("role", "default"), "artifact": built, "check": check})
        else:
            failed_variants.append({"variant": v.get("role", "default"), "check": check})
            halted = True
            break
    return {
        "passed_variants": passed_variants,
        "failed_variants": failed_variants,
        "halted": halted,
        "external_upload": False,
        "cost_usd": 0.0,
    }



