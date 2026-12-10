"""Google ADK agent hierarchy for Sub0 ($0.00 multi-model orchestrator)."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any

import httpx
from google.adk.agents import LlmAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools.agent_tool import AgentTool

from sub0.config import (
    Sub0Config,
    TokenAndRateCaps,
    enforce_no_vertexai,
    load_config,
)

DEFAULT_WORKER_TIMEOUT_SECONDS = 60
OLLAMA_PREFLIGHT_TIMEOUT_SECONDS = 1.5
LOOPBACK_NO_PROXY_HOSTS = ("127.0.0.1", "localhost", "::1")

VALID_TASKS: tuple[str, ...] = ("general", "code-review", "csv-compare")

_TASK_INSTRUCTIONS: dict[str, str] = {
    "general": (
        "You are Sub0, the central zero-cost orchestrator. Plan tasks and delegate "
        "low-latency drafting/summarization to groq_fast_worker, deeper reasoning/coding "
        "to openrouter_free_worker, or privacy-sensitive local work to ollama_local_worker "
        "(when available)."
    ),
    "code-review": (
        "You are Sub0 in code-review mode. Delegate deep bug detection, edge-case analysis, "
        "and refactoring recommendations primarily to openrouter_free_worker, and use "
        "groq_fast_worker only for concise executive summaries. Report exact bugs and fixes."
    ),
    "csv-compare": (
        "You are Sub0 in csv-compare mode. Delegate structured numeric/tabular comparison "
        "and trade-off analysis to openrouter_free_worker, and use groq_fast_worker for "
        "fast markdown table formatting and key takeaways."
    ),
}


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
) -> str:
    """Ensure NO_PROXY and no_proxy include loopback hosts without duplicates."""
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

    for host in LOOPBACK_NO_PROXY_HOSTS:
        if host not in seen:
            seen.add(host)
            merged.append(host)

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

    sub_agents: list[LlmAgent] = [groq_agent, openrouter_agent]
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
