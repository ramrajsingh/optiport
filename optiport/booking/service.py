"""Booking service: Stage 2 hand-off, Stage 3 in-app booking with safety rails.

Rules (docs/SPEC.md §4 Stage 3):
  * nothing is booked without `confirm=True` from the rider;
  * the option is re-quoted right before booking, and if the price rose more
    than `reprice_tolerance` the rider must confirm again;
  * every request carries an idempotency key; repeats return the same booking;
  * every step is written to the audit log.
"""

from __future__ import annotations

import uuid
from enum import Enum
from typing import Awaitable, Callable

from pydantic import BaseModel

from optiport.booking.store import Store
from optiport.config import Settings
from optiport.models import RideOption


class BookingState(str, Enum):
    confirm_pending = "CONFIRM_PENDING"
    handoff = "HANDOFF"  # Stage 2: rider completes booking in the provider app
    requested = "REQUESTED"
    driver_assigned = "DRIVER_ASSIGNED"
    arriving = "ARRIVING"
    in_trip = "IN_TRIP"
    completed = "COMPLETED"
    cancelled = "CANCELLED"
    failed = "FAILED"


TRANSITIONS: dict[BookingState, set[BookingState]] = {
    BookingState.confirm_pending: {BookingState.requested, BookingState.handoff, BookingState.cancelled, BookingState.failed},
    BookingState.handoff: {BookingState.completed, BookingState.cancelled},
    BookingState.requested: {BookingState.driver_assigned, BookingState.cancelled, BookingState.failed},
    BookingState.driver_assigned: {BookingState.arriving, BookingState.cancelled},
    BookingState.arriving: {BookingState.in_trip, BookingState.cancelled},
    BookingState.in_trip: {BookingState.completed},
    BookingState.completed: set(),
    BookingState.cancelled: set(),
    BookingState.failed: set(),
}


class BookingRequest(BaseModel):
    option_id: str
    confirm: bool = False
    idempotency_key: str
    expected_fare: int | None = None


class BookingResult(BaseModel):
    status: str  # confirmation_required | price_changed | booked | handoff | failed
    booking_id: str | None = None
    state: BookingState | None = None
    option: RideOption | None = None
    deeplink: str | None = None
    message: str


class BookingBackend:
    """A provider channel that can place real bookings (Stage 3)."""

    channel = "api"

    async def place(self, option: RideOption) -> str:
        """Place the booking and return the provider's reference."""
        raise NotImplementedError

    async def cancel(self, provider_ref: str) -> None:
        raise NotImplementedError


class OndcBackend(BookingBackend):
    channel = "ondc"

    def __init__(self, settings: Settings):
        self.s = settings

    async def place(self, option: RideOption) -> str:
        # select → init → confirm needs the BPP id/uri + item id captured from
        # on_search; wire this once the BAP is registered on ONDC staging.
        raise NotImplementedError("ONDC select/init/confirm not wired yet (needs registered BAP)")


class UberBackend(BookingBackend):
    channel = "api"

    async def place(self, option: RideOption) -> str:
        # POST https://api.uber.com/v1.2/requests with rider OAuth token (request scope).
        raise NotImplementedError("Uber ride requests need partner access and rider OAuth")


class TransitionError(ValueError):
    pass


class BookingService:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        lookup: Callable[[str], RideOption | None],
        requote: Callable[[RideOption], Awaitable[RideOption | None]],
        backends: dict[str, BookingBackend] | None = None,
    ):
        self.s = settings
        self.store = store
        self.lookup = lookup
        self.requote = requote
        self.backends = backends if backends is not None else {"nammayatri": OndcBackend(settings), "uber": UberBackend()}

    async def book(self, req: BookingRequest) -> BookingResult:
        existing = self.store.booking_by_key(req.idempotency_key)
        if existing:
            opt = RideOption.model_validate_json(existing["option_json"])
            return BookingResult(status="duplicate", booking_id=existing["id"], state=BookingState(existing["state"]),
                                 option=opt, deeplink=opt.deeplink, message="Already processed (idempotency key reused)")

        option = self.lookup(req.option_id)
        if option is None:
            return BookingResult(status="failed", message="Unknown or expired option; run a comparison first")

        if not req.confirm:
            return BookingResult(status="confirmation_required", option=option,
                                 message=f"Confirm booking {option.product} for about ₹{option.fare_estimate}?")

        fresh = await self.requote(option) or option
        expected = req.expected_fare or option.fare_estimate
        if fresh.fare_estimate > expected * (1 + self.s.reprice_tolerance):
            return BookingResult(status="price_changed", option=fresh,
                                 message=f"Price moved from ₹{expected} to ₹{fresh.fare_estimate}; confirm again")

        booking_id = "bk_" + uuid.uuid4().hex[:12]
        backend = self.backends.get(fresh.provider) if self.s.booking_enabled else None
        channel = backend.channel if backend else "deeplink"
        self.store.create_booking(booking_id, req.idempotency_key, fresh.model_dump(mode="json"), channel, BookingState.confirm_pending.value)

        if backend is None:
            self.store.set_state(booking_id, BookingState.handoff.value)
            return BookingResult(status="handoff", booking_id=booking_id, state=BookingState.handoff, option=fresh,
                                 deeplink=fresh.deeplink, message=f"Open {fresh.provider_name} to finish booking")
        try:
            ref = await backend.place(fresh)
        except NotImplementedError as e:
            self.store.audit(booking_id, "backend_unavailable", {"error": str(e)})
            self.store.set_state(booking_id, BookingState.handoff.value)
            return BookingResult(status="handoff", booking_id=booking_id, state=BookingState.handoff, option=fresh,
                                 deeplink=fresh.deeplink, message=f"In-app booking not available yet: {e}. Open {fresh.provider_name} instead")
        except Exception as e:  # provider error
            self.store.set_state(booking_id, BookingState.failed.value)
            return BookingResult(status="failed", booking_id=booking_id, state=BookingState.failed, option=fresh, message=str(e))
        self.store.set_state(booking_id, BookingState.requested.value, provider_ref=ref)
        return BookingResult(status="booked", booking_id=booking_id, state=BookingState.requested, option=fresh,
                             message=f"Requested {fresh.product}; waiting for a driver")

    def transition(self, booking_id: str, to: BookingState) -> BookingState:
        b = self.store.get_booking(booking_id)
        if b is None:
            raise KeyError(booking_id)
        cur = BookingState(b["state"])
        if to not in TRANSITIONS[cur]:
            raise TransitionError(f"cannot go from {cur.value} to {to.value}")
        self.store.set_state(booking_id, to.value)
        return to

    async def cancel(self, booking_id: str) -> BookingState:
        b = self.store.get_booking(booking_id)
        if b is None:
            raise KeyError(booking_id)
        backend = self.backends.get(RideOption.model_validate_json(b["option_json"]).provider)
        if b["provider_ref"] and backend:
            await backend.cancel(b["provider_ref"])
        return self.transition(booking_id, BookingState.cancelled)
