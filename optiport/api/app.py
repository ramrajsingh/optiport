"""FastAPI app: REST API, ONDC callbacks and the web UI."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from optiport.booking.deeplinks import VERIFIED
from optiport.booking.ondc import receive_callback
from optiport.booking.service import BookingRequest, BookingResult, BookingService, TransitionError
from optiport.booking.store import Store
from optiport.config import Settings, get_settings
from optiport.geo import GeocodeError
from optiport.models import CompareResult, TripRequest
from optiport.orchestrator import CompareError, Orchestrator
from optiport.pricing import load_city

STATIC = Path(__file__).parent / "static"


class FeedbackIn(BaseModel):
    provider: str
    product: str
    city: str
    estimate: int = Field(gt=0)
    actual: int = Field(gt=0)
    wait_min: float | None = None


class AgentIn(BaseModel):
    message: str
    history: list[dict] | None = None


def create_app(settings: Settings | None = None, orchestrator: Orchestrator | None = None, store: Store | None = None) -> FastAPI:
    s = settings or get_settings()
    store = store or Store(s.db_path)
    orch = orchestrator or Orchestrator(s, calibration=store.calibration)
    bookings = BookingService(s, store, lookup=orch.get_option, requote=orch.requote)

    app = FastAPI(title="OptiPort", version="0.1.0", description="Compare and book the best ride across Indian ride-hailing apps")

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/v1/providers")
    async def providers(city: str = "bengaluru"):
        card = load_city(city)
        return [
            {
                "key": p.key,
                "name": p.name,
                "live_quotes": p.live_enabled,
                "booking_channels": list(p.booking_channels),
                "deeplink_verified": VERIFIED.get(p.key, False),
                "products": [{"product": x.product, "vehicle_class": x.vehicle_class.value} for x in card.for_provider(p.key)],
            }
            for p in orch.providers
        ]

    @app.post("/v1/compare", response_model=CompareResult)
    async def compare(trip: TripRequest):
        try:
            return await orch.compare(trip)
        except (GeocodeError, CompareError) as e:
            raise HTTPException(status_code=422, detail=str(e)) from e

    @app.post("/v1/agent")
    async def agent(body: AgentIn):
        from optiport.agent import AgentUnavailable, run_agent

        try:
            return await run_agent(body.message, orch, settings=s, history=body.history)
        except AgentUnavailable as e:
            raise HTTPException(status_code=503, detail=str(e)) from e

    @app.post("/v1/feedback")
    async def feedback(fb: FeedbackIn):
        store.add_feedback(fb.provider, fb.product, fb.city, fb.estimate, fb.actual, fb.wait_min)
        return {"ok": True, "calibration": store.calibration(fb.provider, fb.city)}

    @app.post("/v1/bookings", response_model=BookingResult)
    async def book(req: BookingRequest):
        return await bookings.book(req)

    @app.get("/v1/bookings/{booking_id}")
    async def booking(booking_id: str):
        b = store.get_booking(booking_id)
        if not b:
            raise HTTPException(404, "booking not found")
        return {**{k: b[k] for k in ("id", "state", "channel", "provider_ref", "created_at", "updated_at")},
                "audit": store.audit_trail(booking_id)}

    @app.post("/v1/bookings/{booking_id}/cancel")
    async def cancel(booking_id: str):
        try:
            state = await bookings.cancel(booking_id)
        except KeyError:
            raise HTTPException(404, "booking not found") from None
        except TransitionError as e:
            raise HTTPException(409, str(e)) from e
        return {"id": booking_id, "state": state}

    # ONDC / Beckn callbacks (Stage 3): on_search, on_select, on_init, on_confirm, on_status ...
    @app.post("/ondc/{action}")
    async def ondc_callback(action: str, payload: dict):
        if not action.startswith("on_"):
            raise HTTPException(404)
        # TODO: verify the BPP's Authorization signature against its public key in
        # the ONDC registry before trusting a callback (needed before going live).
        if not receive_callback(action, payload) and action in ("on_status", "on_update", "on_cancel"):
            bookings.handle_ondc_update(action, payload)
        return {"message": {"ack": {"status": "ACK"}}}

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    return app
