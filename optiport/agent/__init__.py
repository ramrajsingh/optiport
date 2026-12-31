"""Natural-language front door.

The agent turns requests like "cheapest way from Indiranagar to the airport at
5am, 2 bags" into a `compare_rides` call and explains the result. It never books:
booking needs the rider's explicit confirmation through the API/UI.

Backends (``OPTIPORT_AGENT_PROVIDER``):
  * ``anthropic`` (default): Claude via the Messages API tool runner;
  * ``openai``, ``gemini``, ``groq``, ``openrouter``, ``ollama``,
    ``openai_compatible``: any OpenAI-compatible chat-completions endpoint
    (needs ``pip install optiport[openai]``).
"""

from __future__ import annotations

from typing import Any

from optiport.agent.core import SYSTEM, AgentUnavailable, _summarise
from optiport.config import Settings, get_settings
from optiport.orchestrator import Orchestrator

__all__ = ["SYSTEM", "AgentUnavailable", "_summarise", "run_agent"]


async def run_agent(
    message: str,
    orch: Orchestrator,
    *,
    settings: Settings | None = None,
    history: list[dict] | None = None,
    client: Any | None = None,
) -> dict:
    s = settings or get_settings()
    if s.agent_provider == "anthropic":
        from optiport.agent.claude import run_claude

        return await run_claude(message, orch, s, history, client)
    from optiport.agent.openai_compat import run_openai_compat

    return await run_openai_compat(message, orch, s, history, client)
