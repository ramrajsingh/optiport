"""Claude backend: Messages API tool runner."""

from __future__ import annotations

import anthropic
from anthropic import beta_async_tool

from optiport.agent.core import (
    COMPARE_DESCRIPTION,
    LIST_DESCRIPTION,
    MAX_ITERATIONS,
    SYSTEM,
    AgentTools,
    AgentUnavailable,
    user_turn,
)
from optiport.config import Settings
from optiport.orchestrator import Orchestrator


async def run_claude(
    message: str,
    orch: Orchestrator,
    s: Settings,
    history: list[dict] | None,
    client: anthropic.AsyncAnthropic | None,
) -> dict:
    tools = AgentTools(orch)

    @beta_async_tool(description=COMPARE_DESCRIPTION)
    async def compare_rides(
        pickup: str,
        drop: str,
        optimize: str = "balanced",
        depart_at: str | None = None,
        passengers: int = 1,
        luggage: bool = False,
    ) -> str:
        """Compare ride options across ride-hailing apps.

        Args:
            pickup: Pickup place name or "lat,lng", e.g. "Koramangala, Bengaluru".
            drop: Drop place name or "lat,lng".
            optimize: One of "cheapest", "fastest", "balanced".
            depart_at: Optional ISO 8601 departure time with +05:30 offset; omit for now.
            passengers: Number of riders, 1-6.
            luggage: True if the rider has bags (excludes bike taxis and carpool).
        """
        return await tools.compare_rides(pickup, drop, optimize, depart_at, passengers, luggage)

    @beta_async_tool(description=LIST_DESCRIPTION)
    async def list_providers() -> str:
        """List ride providers."""
        return await tools.list_providers()

    messages = list(history or []) + [user_turn(message)]
    model = s.agent_model or "claude-opus-5-6"
    try:
        client = client or anthropic.AsyncAnthropic()
        runner = client.beta.messages.tool_runner(
            model=model,
            max_tokens=16000,
            system=SYSTEM,
            tools=[compare_rides, list_providers],
            messages=messages,
            output_config={"effort": s.agent_effort},
            # If a safety classifier declines, the API re-runs the turn on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            thread=False,  # fallbacks are skipped on threaded Opus 5.6 runs; loops here are short anyway
            max_iterations=MAX_ITERATIONS,
        )
        final = await runner.until_done()
    except anthropic.AuthenticationError as e:
        raise AgentUnavailable("Claude credentials missing or invalid: run `ant auth login` or set ANTHROPIC_API_KEY") from e
    except anthropic.APIConnectionError as e:
        raise AgentUnavailable(f"cannot reach the Claude API: {e}") from e
    except anthropic.AnthropicError as e:
        raise AgentUnavailable(f"agent error: {e}") from e

    if final.stop_reason == "refusal":
        reply = "Sorry, I can't help with that request."
    else:
        reply = "\n".join(b.text for b in final.content if b.type == "text").strip()
    return tools.output(reply, final.stop_reason)
