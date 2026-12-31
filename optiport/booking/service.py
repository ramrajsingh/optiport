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

from optiport.booking.ondc import OndcClient, OndcError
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
    # Needed by providers that dispatch a driver to the rider (ONDC init).
    rider_name: str | None = None
    rider_phone: str | None = None


class BookingResult(BaseModel):
    status: str  # confirmation_required | price_changed | booked | handoff | failed
    booking_id: str | None = None
    state: BookingState | None = None
    option: RideOption | None = None
    deeplink: str | None = None
    message: str


class BookingNotPossible(Exception):
    """This option can't be booked in-app (missing data); hand off to the provider app."""


class PriceChanged(Exception):
    """The provider's firm quote is above the shown fare by more than the tolerance."""

    def __init__(self, new_fare: int):
        super().__init__(f"provider quoted ₹{new_fare}")
        self.new_fare = new_fare


class BookingBackend:
    """A provider channel that can place real bookings (Stage 3)."""

    channel = "api"

    async def place(self, option: RideOption, rider: BookingRequest) -> str:
        """Place the booking and return the provider's reference."""
        raise NotImplementedError

    async def cancel(self, provider_ref: str, option: RideOption) -> None:
        raise NotImplementedError


class OndcBackend(BookingBackend):
    """Namma Yatri (and other TRV10 BPPs) over ONDC: select → init → confirm."""

    channel = "ondc"

    def __init__(self, settings: Settings, client: OndcClient | None = None):
        self.s = settings
        self.client = client or OndcClient(settings)

    @staticmethod
    def _ref(option: RideOption) -> dict:
        ref = option.booking_ref or {}
        if ref.get("channel") != "ondc" or not all(ref.get(k) for k in ("bpp_id", "bpp_uri", "item_id", "transaction_id")):
            raise BookingNotPossible("this fare is an estimate, not a live ONDC quote")
        return ref

    async def place(self, option: RideOption, rider: BookingRequest) -> str:
        ref = self._ref(option)
        if not rider.rider_phone:
            raise BookingNotPossible("a phone number is needed so the driver can reach you")
        bpp = {"bpp_id": ref["bpp_id"], "bpp_uri": ref["bpp_uri"]}
        txn = ref["transaction_id"]
        selected = await self.client.select(bpp, txn, ref.get("provider_id", ""), ref["item_id"], ref.get("fulfillment_id"))
        quoted = selected.get("quote", {}).get("price", {}).get("value")
        if quoted is not None:
            fare = int(float(quoted))
            if fare > option.fare_estimate * (1 + self.s.reprice_tolerance):
                raise PriceChanged(fare)
        initialised = await self.client.init(bpp, txn, selected, rider.rider_name or "Rider", rider.rider_phone)
        created = await self.client.confirm(bpp, txn, initialised)
        return created["id"]

    async def cancel(self, provider_ref: str, option: RideOption) -> None:
        ref = self._ref(option)
        await self.client.cancel({"bpp_id": ref["bpp_id"], "bpp_uri": ref["bpp_uri"]}, ref["transaction_id"], provider_ref)


# TRV10 fulfillment state codes → booking states. TODO: confirm the codes Namma
# Yatri sends on ONDC staging.
ONDC_STATES: dict[str, BookingState] = {
    "RIDE_ASSIGNED": BookingState.driver_assigned,
    "RIDE_ENROUTE_PICKUP": BookingState.arriving,
    "RIDE_ARRIVED_PICKUP": BookingState.arriving,
    "RIDE_STARTED": BookingState.in_trip,
    "RIDE_ENDED": BookingState.completed,
    "RIDE_CANCELLED": BookingState.cancelled,
}
_PROGRESS = [BookingState.requested, BookingState.driver_assigned, BookingState.arriving,
             BookingState.in_trip, BookingState.completed]


class UberBackend(BookingBackend):
    channel = "api"

    async def place(self, option: RideOption, rider: BookingRequest) -> str:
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
            ref = await backend.place(fresh, req)
        except BookingNotPossible as e:
            self.store.audit(booking_id, "handoff", {"reason": str(e)})
            self.store.set_state(booking_id, BookingState.handoff.value)
            return BookingResult(status="handoff", booking_id=booking_id, state=BookingState.handoff, option=fresh,
                                 deeplink=fresh.deeplink, message=f"Can't book in-app: {e}. Open {fresh.provider_name} instead")
        except PriceChanged as e:
            self.store.audit(booking_id, "price_changed", {"shown": fresh.fare_estimate, "quoted": e.new_fare})
            self.store.set_state(booking_id, BookingState.cancelled.value)
            moved = fresh.model_copy(update={"fare_low": e.new_fare, "fare_high": e.new_fare, "fare_estimate": e.new_fare})
            return BookingResult(status="price_changed", booking_id=booking_id, state=BookingState.cancelled, option=moved,
                                 message=f"{fresh.provider_name} quoted ₹{e.new_fare} (shown ₹{fresh.fare_estimate}); "
                                         "confirm again with a new idempotency key")
        except NotImplementedError as e:
            self.store.audit(booking_id, "backend_unavailable", {"error": str(e)})
            self.store.set_state(booking_id, BookingState.handoff.value)
            return BookingResult(status="handoff", booking_id=booking_id, state=BookingState.handoff, option=fresh,
                                 deeplink=fresh.deeplink, message=f"In-app booking not available yet: {e}. Open {fresh.provider_name} instead")
        except Exception as e:  # provider error (OndcError, HTTP errors, ...)
            self.store.audit(booking_id, "backend_error", {"error": str(e)})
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
        option = RideOption.model_validate_json(b["option_json"])
        backend = self.backends.get(option.provider)
        cur = BookingState(b["state"])
        if BookingState.cancelled not in TRANSITIONS[cur]:
            raise TransitionError(f"cannot go from {cur.value} to {BookingState.cancelled.value}")
        if b["provider_ref"] and backend and b["channel"] == backend.channel:
            await backend.cancel(b["provider_ref"], option)
        return self.transition(booking_id, BookingState.cancelled)

    def handle_ondc_update(self, action: str, payload: dict) -> BookingState | None:
        """Apply an unsolicited on_status/on_update/on_cancel push from a BPP."""
        order = payload.get("message", {}).get("order", {})
        b = self.store.booking_by_provider_ref(order.get("id") or "") if order.get("id") else None
        if b is None:
            return None
        code = None
        for f in order.get("fulfillments", []):
            code = f.get("state", {}).get("descriptor", {}).get("code") or code
        if action == "on_cancel" or order.get("status") == "CANCELLED":
            code = "RIDE_CANCELLED"
        target = ONDC_STATES.get(code or "")
        cur = BookingState(b["state"])
        detail = {"action": action, "code": code, "from": cur.value}
        if target is None or target == cur:
            self.store.audit(b["id"], "ondc_update_ignored", detail)
            return None
        forward = cur in _PROGRESS and target in _PROGRESS and _PROGRESS.index(target) > _PROGRESS.index(cur)
        cancel = target == BookingState.cancelled and cur not in (BookingState.completed, BookingState.cancelled, BookingState.failed)
        if not (forward or cancel):
            self.store.audit(b["id"], "ondc_update_ignored", detail)
            return None
        self.store.audit(b["id"], "ondc_update", detail)
        self.store.set_state(b["id"], target.value)
        return target
