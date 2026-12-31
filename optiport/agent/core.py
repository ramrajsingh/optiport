"""Provider-independent agent pieces: system prompt, tools, result summary."""

from __future__ import annotations

import json
from datetime import datetime

from optiport.config import IST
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

MAX_ITERATIONS = 6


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


def user_turn(message: str) -> dict:
    now = datetime.now(IST).strftime("%A %d %B %Y, %H:%M IST")
    return {"role": "user", "content": f"[Current time: {now}]\n{message}"}


class AgentTools:
    """The agent's tools as plain async methods; each backend wraps them in its own tool format."""

    def __init__(self, orch: Orchestrator):
        self.orch = orch
        self.result: CompareResult | None = None

    async def compare_rides(
        self,
        pickup: str,
        drop: str,
        optimize: str = "balanced",
        depart_at: str | None = None,
        passengers: int = 1,
        luggage: bool = False,
    ) -> str:
        try:
            trip = TripRequest(
                pickup=pickup, drop=drop, optimize=optimize,
                depart_at=datetime.fromisoformat(depart_at) if depart_at else None,
                passengers=passengers, luggage=luggage,
            )
            res = await self.orch.compare(trip)
        except (GeocodeError, CompareError, ValueError, TypeError) as e:
            return json.dumps({"error": str(e)})
        self.result = res
        return json.dumps(_summarise(res))

    async def list_providers(self) -> str:
        return json.dumps([
            {"provider": p.name, "live_prices": p.live_enabled, "booking": list(p.booking_channels)}
            for p in self.orch.providers
        ])

    def output(self, reply: str, stop_reason: str | None) -> dict:
        return {
            "reply": reply or "No answer.",
            "result": self.result.model_dump(mode="json") if self.result else None,
            "stop_reason": stop_reason,
        }


COMPARE_DESCRIPTION = "Compare ride options (fare, pickup time, total time) across ride-hailing apps."
LIST_DESCRIPTION = "List the ride providers OptiPort compares and whether their prices are live or estimated."

# JSON Schema for backends that take tools as plain schemas (OpenAI-compatible chat APIs).
COMPARE_SCHEMA = {
    "type": "object",
    "properties": {
        "pickup": {"type": "string", "description": 'Pickup place name or "lat,lng", e.g. "Koramangala, Bengaluru".'},
        "drop": {"type": "string", "description": 'Drop place name or "lat,lng".'},
        "optimize": {"type": "string", "enum": ["cheapest", "fastest", "balanced"]},
        "depart_at": {"type": "string", "description": "Optional ISO 8601 departure time with +05:30 offset; omit for now."},
        "passengers": {"type": "integer", "minimum": 1, "maximum": 6},
        "luggage": {"type": "boolean", "description": "True if the rider has bags (excludes bike taxis and carpool)."},
    },
    "required": ["pickup", "drop"],
    "additionalProperties": False,
}
