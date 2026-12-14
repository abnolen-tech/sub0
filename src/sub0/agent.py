"""Google ADK agent hierarchy for Sub0 ($0.00 multi-model orchestrator)."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable, Mapping, MutableMapping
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
QWEN4_WORKER_TIMEOUT_SECONDS = 120.0
QWEN4_HEALTH_TIMEOUT_SECONDS = 2.0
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


def is_qwen4_reachable(
    api_base: str | None = None,
    *,
    timeout: float = QWEN4_HEALTH_TIMEOUT_SECONDS,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True if the local Qwen4 /health endpoint responds with HTTP 200 within timeout."""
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


def is_ollama_reachable(
    base_url: str,
    *,
    timeout: float = OLLAMA_PREFLIGHT_TIMEOUT_SECONDS,
) -> bool:
    """Return True if local Ollama responds on its loopback endpoint within timeout."""
    probe_url = f"{base_url.rstrip('/')}/api/tags"
    try:
        response = httpx.get(probe_url, timeout=timeout)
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
        ),
        description="Zero-cost OpenRouter ':free' worker for coding and reasoning tasks.",
        instruction=(
            "You are a zero-cost worker running on an OpenRouter ':free' model. "
            "Provide clear, well-structured technical responses."
        ),
    )

    sub_agents: list[LlmAgent] = []
    if cfg.include_qwen4 and cfg.qwen4_model:
        sub_agents.append(create_qwen4_local_worker(cfg, env=source_env))

    sub_agents.extend([groq_agent, openrouter_agent])
    tools: list[AgentTool] = []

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
