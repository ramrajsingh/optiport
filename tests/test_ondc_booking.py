"""ONDC (Namma Yatri) booking end to end against a fake BPP."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from optiport.booking.ondc import OndcClient, OndcError, receive_callback
from optiport.booking.service import BookingRequest, BookingService, BookingState, OndcBackend
from optiport.models import TripRequest

BPP = {"bpp_id": "nammayatri.bpp", "bpp_uri": "https://bpp.test/beckn"}


class FakeBpp:
    """Answers each Beckn POST with an ACK, then sends the on_* callback."""

    def __init__(self, quote: int = 150, error_on: str | None = None):
        self.quote = quote
        self.error_on = error_on
        self.calls: list[str] = []
        self.bodies: dict[str, dict] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        action = body["context"]["action"]
        self.calls.append(action)
        self.bodies[action] = body
        ctx = {**body["context"], "action": f"on_{action}", "bpp_id": BPP["bpp_id"], "bpp_uri": BPP["bpp_uri"]}
        cb = {"context": ctx, "message": self.answer(action, body["message"])}
        if action == self.error_on:
            cb["error"] = {"code": "30004", "message": "item not found"}
        asyncio.get_running_loop().call_soon(receive_callback, f"on_{action}", cb)
        return httpx.Response(200, json={"message": {"ack": {"status": "ACK"}}})

    def answer(self, action: str, msg: dict) -> dict:
        if action == "select":
            return {"order": {**msg["order"], "quote": {"price": {"currency": "INR", "value": str(self.quote)}}}}
        if action == "init":
            return {"order": {**msg["order"], "quote": {"price": {"value": str(self.quote)}}}}
        if action == "confirm":
            return {"order": {**msg["order"], "id": "ord-42", "status": "ACTIVE"}}
        if action == "cancel":
            return {"order": {"id": msg["order_id"], "status": "CANCELLED"}}
        return {}


@pytest.fixture
def ondc_settings(settings):
    return settings.model_copy(update={"booking_enabled": True, "ondc_callback_timeout_s": 1.0})


def live_option(orch, opt):
    """Turn an estimate into a live ONDC quote, as NammaYatriProvider.live_quotes would."""
    live = opt.model_copy(update={"booking_ref": {
        "channel": "ondc", **BPP, "provider_id": "ny", "item_id": "auto-1",
        "fulfillment_id": "f1", "transaction_id": "txn-1"}})
    orch._options[opt.id] = live
    return live


async def make_service(ondc_settings, orch, store, bpp: FakeBpp):
    res = await orch.compare(TripRequest(pickup="Indiranagar", drop="Whitefield", providers=["nammayatri"]))
    opt = live_option(orch, res.options[0])
    client = OndcClient(ondc_settings, httpx.AsyncClient(transport=httpx.MockTransport(bpp.handler)))
    backend = OndcBackend(ondc_settings, client)

    async def requote(o):  # keep the live quote (the real requote runs a fresh ONDC search)
        return orch.get_option(o.id)

    svc = BookingService(ondc_settings, store, orch.get_option, requote, backends={"nammayatri": backend})
    return svc, opt


async def test_full_booking_and_status_updates(ondc_settings, orch, store):
    bpp = FakeBpp()
    svc, opt = await make_service(ondc_settings, orch, store, bpp)
    bpp.quote = opt.fare_estimate
    r = await svc.book(BookingRequest(option_id=opt.id, confirm=True, idempotency_key="k1",
                                      rider_name="Asha", rider_phone="9999999999"))
    assert r.status == "booked", r.message
    assert bpp.calls == ["select", "init", "confirm"]
    assert store.get_booking(r.booking_id)["provider_ref"] == "ord-42"
    init = bpp.bodies["init"]
    assert init["context"]["transaction_id"] == "txn-1" and init["context"]["bpp_id"] == BPP["bpp_id"]
    assert init["message"]["order"]["fulfillments"][0]["customer"]["contact"]["phone"] == "9999999999"
    assert init["message"]["order"]["payments"][0]["type"] == "ON-FULFILLMENT"

    def push(code, action="on_update"):
        return svc.handle_ondc_update(action, {"context": {"transaction_id": "txn-1"}, "message": {"order": {
            "id": "ord-42", "fulfillments": [{"state": {"descriptor": {"code": code}}}]}}})

    assert push("RIDE_ASSIGNED") == BookingState.driver_assigned
    assert push("RIDE_ARRIVED_PICKUP") == BookingState.arriving
    assert push("RIDE_ASSIGNED") is None  # backwards: ignored
    assert push("RIDE_ENDED", "on_status") == BookingState.completed  # forward jump allowed
    events = [a["event"] for a in store.audit_trail(r.booking_id)]
    assert "ondc_update_ignored" in events


async def test_price_rise_at_select_stops_before_init(ondc_settings, orch, store):
    bpp = FakeBpp()
    svc, opt = await make_service(ondc_settings, orch, store, bpp)
    bpp.quote = int(opt.fare_estimate * 1.5)
    r = await svc.book(BookingRequest(option_id=opt.id, confirm=True, idempotency_key="k2", rider_phone="9"))
    assert r.status == "price_changed" and r.option.fare_estimate == bpp.quote
    assert bpp.calls == ["select"]
    assert store.get_booking(r.booking_id)["state"] == BookingState.cancelled.value


async def test_no_phone_hands_off_without_calling_bpp(ondc_settings, orch, store):
    bpp = FakeBpp()
    svc, opt = await make_service(ondc_settings, orch, store, bpp)
    r = await svc.book(BookingRequest(option_id=opt.id, confirm=True, idempotency_key="k3"))
    assert r.status == "handoff" and "phone" in r.message and not bpp.calls


async def test_bpp_error_fails_booking(ondc_settings, orch, store):
    bpp = FakeBpp(error_on="init")
    svc, opt = await make_service(ondc_settings, orch, store, bpp)
    bpp.quote = opt.fare_estimate
    r = await svc.book(BookingRequest(option_id=opt.id, confirm=True, idempotency_key="k4", rider_phone="9"))
    assert r.status == "failed" and "item not found" in r.message


async def test_cancel_calls_bpp(ondc_settings, orch, store):
    bpp = FakeBpp()
    svc, opt = await make_service(ondc_settings, orch, store, bpp)
    bpp.quote = opt.fare_estimate
    r = await svc.book(BookingRequest(option_id=opt.id, confirm=True, idempotency_key="k5", rider_phone="9"))
    assert await svc.cancel(r.booking_id) == BookingState.cancelled
    assert bpp.calls[-1] == "cancel" and bpp.bodies["cancel"]["message"]["order_id"] == "ord-42"


async def test_no_callback_times_out(ondc_settings):
    def silent(request):
        return httpx.Response(200, json={"message": {"ack": {"status": "ACK"}}})

    s = ondc_settings.model_copy(update={"ondc_callback_timeout_s": 0.05})
    client = OndcClient(s, httpx.AsyncClient(transport=httpx.MockTransport(silent)))
    with pytest.raises(OndcError, match="in time"):
        await client.select(BPP, "t", "ny", "i1")


async def test_nack_raises(ondc_settings):
    def nack(request):
        return httpx.Response(200, json={"message": {"ack": {"status": "NACK"}}, "error": {"code": "10001"}})

    client = OndcClient(ondc_settings, httpx.AsyncClient(transport=httpx.MockTransport(nack)))
    with pytest.raises(OndcError, match="NACK"):
        await client.select(BPP, "t", "ny", "i1")


def test_unsolicited_status_reaches_booking_via_api(ondc_settings, orch, store):
    from fastapi.testclient import TestClient

    from optiport.api.app import create_app

    store.create_booking("bk_x", "key-x", orch_option_json(), "ondc", BookingState.requested.value)
    store.set_state("bk_x", BookingState.requested.value, provider_ref="ord-77")
    client = TestClient(create_app(ondc_settings, orch, store))
    r = client.post("/ondc/on_status", json={"context": {"transaction_id": "t", "message_id": "new"},
                                             "message": {"order": {"id": "ord-77", "fulfillments": [
                                                 {"state": {"descriptor": {"code": "RIDE_STARTED"}}}]}}})
    assert r.json()["message"]["ack"]["status"] == "ACK"
    assert store.get_booking("bk_x")["state"] == BookingState.in_trip.value


def orch_option_json() -> dict:
    return {"id": "o1", "provider": "nammayatri", "provider_name": "Namma Yatri", "product": "Auto",
            "vehicle_class": "auto", "fare_low": 100, "fare_high": 120, "fare_estimate": 110,
            "pickup_eta_min": 4, "trip_duration_min": 30, "total_time_min": 34, "distance_km": 12}


def test_catalog_item_carries_booking_ref():
    from optiport.booking.ondc import parse_on_search

    items = parse_on_search({
        "context": {"transaction_id": "t9", **BPP},
        "message": {"catalog": {"providers": [{
            "id": "ny", "fulfillments": [{"id": "f1", "vehicle": {"category": "AUTO_RICKSHAW"}}],
            "items": [{"id": "i1", "fulfillment_ids": ["f1"], "price": {"value": "99"}}]}]}},
    })
    ref = items[0].booking_ref()
    assert ref == {"channel": "ondc", **BPP, "provider_id": "ny", "item_id": "i1",
                   "fulfillment_id": "f1", "transaction_id": "t9"}
