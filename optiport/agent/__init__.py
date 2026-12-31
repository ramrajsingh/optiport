"""Natural-language front door, powered by Claude (Messages API tool runner).

The agent turns requests like "cheapest way from Indiranagar to the airport at
5am, 2 bags" into a `compare_rides` call and explains the result. It never books:
booking needs the rider's explicit confirmation through the API/UI.
"""

from __future__ import annotations

import json
from datetime import datetime

import anthropic
from anthropic import beta_async_tool

from optiport.config import IST, Settings, get_settings
from optiport.geo import GeocodeError
from optiport.models import CompareResult, TripRequest
from optiport.orchestrator import CompareError, Orchestrator

SYSTEM = """You are OptiPort, a ride-comparison assistant for Indian cities.
Riders tell you where they are going; you find the best ride across Uber, Ola,
Namma Yatri, Rapido and Quick Ride using the compare_rides tool.

How to work:
- Call compare_rides once you know pickup and drop. If either is missing, ask for it in one short question.
- Infer `optimize` from the wording: cheap/budget -> cheapest; quick/urgent/late -> fastest; otherwise balanced.
- Resolve relative times ("at 5am", "tonight 10") against the current time in the user message; pass ISO 8601 with +05:30.
- Bags or luggage -> luggage=true. Group size -> passengers.
- Reply in 3-6 short lines: the recommended option with fare range and total time, the cheapest and fastest if different, and any warning that matters (night charges, demand pricing, estimates are approximate).
- Fares marked "estimate" are approximations from rate cards; say so plainly once.
- You cannot book rides. If asked, point the rider to the "Open <app>" link or the booking button, which asks them to confirm."""


class AgentUnavailable(RuntimeError):
    pass


def _summarise(res: CompareResult, top: int = 6) -> dict:
    """Compact view of a comparison for the model."""
    b = res.badges
    return {
        "pickup": res.pickup.label, "drop": res.drop.label, "city": res.city,
        "depart_at": res.depart_at.isoformat(), "distance_km": res.route.distance_km,
        "road_minutes": res.route.duration_min,
        "badges": {"cheapest": b.cheapest, "fastest": b.fastest, "best_value": b.best_value},
        "options": [
            {
                "id": o.id, "provider": o.provider_name, "product": o.product, "class": o.vehicle_class.value,
                "fare_inr": [o.fare_low, o.fare_high], "pickup_min": o.pickup_eta_min,
                "total_min": o.total_time_min, "source": o.source.value, "notes": o.notes,
            }
            for o in res.options[:top]
        ],
        "warnings": res.warnings,
    }


async def run_agent(
    message: str,
    orch: Orchestrator,
    *,
    settings: Settings | None = None,
    history: list[dict] | None = None,
    client: anthropic.AsyncAnthropic | None = None,
) -> dict:
    s = settings or get_settings()
    state: dict = {"result": None}

    @beta_async_tool
    async def compare_rides(
        pickup: str,
        drop: str,
        optimize: str = "balanced",
        depart_at: str | None = None,
        passengers: int = 1,
        luggage: bool = False,
    ) -> str:
        """Compare ride options (fare, pickup time, total time) across ride-hailing apps.

        Args:
            pickup: Pickup place name or "lat,lng", e.g. "Koramangala, Bengaluru".
            drop: Drop place name or "lat,lng".
            optimize: One of "cheapest", "fastest", "balanced".
            depart_at: Optional ISO 8601 departure time with +05:30 offset; omit for now.
            passengers: Number of riders, 1-6.
            luggage: True if the rider has bags (excludes bike taxis and carpool).
        """
        try:
            trip = TripRequest(
                pickup=pickup, drop=drop, optimize=optimize,
                depart_at=datetime.fromisoformat(depart_at) if depart_at else None,
                passengers=passengers, luggage=luggage,
            )
            res = await orch.compare(trip)
        except (GeocodeError, CompareError, ValueError) as e:
            return json.dumps({"error": str(e)})
        state["result"] = res
        return json.dumps(_summarise(res))

    @beta_async_tool
    async def list_providers() -> str:
        """List the ride providers OptiPort compares and whether their prices are live or estimated."""
        return json.dumps([
            {"provider": p.name, "live_prices": p.live_enabled, "booking": list(p.booking_channels)}
            for p in orch.providers
        ])

    now = datetime.now(IST).strftime("%A %d %B %Y, %H:%M IST")
    messages = list(history or []) + [{"role": "user", "content": f"[Current time: {now}]\n{message}"}]

    try:
        client = client or anthropic.AsyncAnthropic()
        runner = client.beta.messages.tool_runner(
            model=s.agent_model,
            max_tokens=16000,
            system=SYSTEM,
            tools=[compare_rides, list_providers],
            messages=messages,
            output_config={"effort": s.agent_effort},
            # If a safety classifier declines, the API re-runs the turn on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            thread=False,  # fallbacks are skipped on threaded Opus 5.6 runs; loops here are short anyway
            max_iterations=6,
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
    res: CompareResult | None = state["result"]
    return {
        "reply": reply or "No answer.",
        "result": res.model_dump(mode="json") if res else None,
        "stop_reason": final.stop_reason,
    }
