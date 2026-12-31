from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from optiport.api.app import create_app
from optiport.booking.deeplinks import build_deeplink
from optiport.booking.ondc import OndcClient, parse_on_search, receive_callback
from optiport.booking.service import BookingBackend, BookingRequest, BookingService, BookingState, TransitionError
from optiport.models import Location, TripRequest

TRIP = {"pickup": "Koramangala", "drop": "Kempegowda Airport", "optimize": "cheapest",
        "depart_at": "2027-01-03T12:00:00+05:30"}


@pytest.fixture
def client(settings, orch, store):
    return TestClient(create_app(settings, orch, store))


def test_health_providers_and_ui(client):
    assert client.get("/health").json() == {"ok": True}
    provs = client.get("/v1/providers").json()
    assert {p["key"] for p in provs} == {"uber", "ola", "nammayatri", "rapido", "quickride"}
    assert client.get("/").status_code == 200


def test_compare_endpoint(client):
    r = client.post("/v1/compare", json=TRIP)
    assert r.status_code == 200
    body = r.json()
    assert body["recommended"]["id"] == body["badges"]["cheapest"]
    assert body["options"][0]["deeplink"]


def test_compare_bad_place_is_422(client):
    r = client.post("/v1/compare", json={"pickup": "zzzz-unknown", "drop": "Koramangala"})
    assert r.status_code == 422


def test_feedback_endpoint(client):
    for actual in (110, 120, 130):
        r = client.post("/v1/feedback", json={"provider": "uber", "product": "Uber Go", "city": "bengaluru",
                                              "estimate": 100, "actual": actual})
    assert r.json()["calibration"] == 1.2


def test_booking_flow_handoff(client):
    opt = client.post("/v1/compare", json=TRIP).json()["options"][0]
    # 1) no confirm → asks for confirmation, books nothing
    r = client.post("/v1/bookings", json={"option_id": opt["id"], "idempotency_key": "k1"}).json()
    assert r["status"] == "confirmation_required" and r["booking_id"] is None
    # 2) confirm → Stage 2 hand-off (booking disabled)
    r = client.post("/v1/bookings", json={"option_id": opt["id"], "idempotency_key": "k2", "confirm": True,
                                          "expected_fare": opt["fare_estimate"]}).json()
    assert r["status"] == "handoff" and r["deeplink"]
    bid = r["booking_id"]
    # 3) same idempotency key → same booking
    again = client.post("/v1/bookings", json={"option_id": opt["id"], "idempotency_key": "k2", "confirm": True}).json()
    assert again["booking_id"] == bid and again["status"] == "duplicate"
    status = client.get(f"/v1/bookings/{bid}").json()
    assert status["state"] == "HANDOFF"
    assert [a["event"] for a in status["audit"]][:1] == ["created"]
    assert client.post(f"/v1/bookings/{bid}/cancel").json()["state"] == "CANCELLED"
    assert client.post(f"/v1/bookings/{bid}/cancel").status_code == 409


def test_unknown_option(client):
    r = client.post("/v1/bookings", json={"option_id": "nope", "idempotency_key": "x", "confirm": True}).json()
    assert r["status"] == "failed"


class FakeBackend(BookingBackend):
    channel = "api"

    def __init__(self):
        self.placed = []

    async def place(self, option, rider):
        self.placed.append(option.id)
        return "prov-123"

    async def cancel(self, ref, option):
        pass


async def test_stage3_booking_and_price_guard(settings, orch, store):
    s = settings.model_copy(update={"booking_enabled": True})
    res = await orch.compare(TripRequest(pickup="Indiranagar", drop="Whitefield", providers=["uber"]))
    opt = res.options[0]
    backend = FakeBackend()
    svc = BookingService(s, store, orch.get_option, orch.requote, backends={"uber": backend})

    # price moved more than tolerance → must confirm again
    r = await svc.book(BookingRequest(option_id=opt.id, confirm=True, idempotency_key="a",
                                      expected_fare=int(opt.fare_estimate * 0.5)))
    assert r.status == "price_changed" and not backend.placed

    r = await svc.book(BookingRequest(option_id=opt.id, confirm=True, idempotency_key="b",
                                      expected_fare=opt.fare_estimate))
    assert r.status == "booked" and r.state == BookingState.requested
    assert store.get_booking(r.booking_id)["provider_ref"] == "prov-123"
    svc.transition(r.booking_id, BookingState.driver_assigned)
    with pytest.raises(TransitionError):
        svc.transition(r.booking_id, BookingState.completed)


async def test_unwired_backend_falls_back_to_handoff(settings, orch, store):
    s = settings.model_copy(update={"booking_enabled": True})
    res = await orch.compare(TripRequest(pickup="Indiranagar", drop="Whitefield", providers=["nammayatri"]))
    svc = BookingService(s, store, orch.get_option, orch.requote)
    r = await svc.book(BookingRequest(option_id=res.options[0].id, confirm=True, idempotency_key="c"))
    # estimate-only option (no live ONDC quote) → hand off to the app
    assert r.status == "handoff" and "estimate" in r.message


def test_uber_deeplink_has_coordinates():
    url = build_deeplink("uber", Location(lat=12.9, lng=77.6, label="A"), Location(lat=13.1, lng=77.7, label="B"))
    q = parse_qs(urlparse(url).query)
    assert q["pickup[latitude]"] == ["12.9"] and q["dropoff[longitude]"] == ["77.7"]


def test_ondc_search_payload_and_catalog_parse(settings):
    msg = OndcClient(settings).search_message(Location(lat=12.9, lng=77.6), Location(lat=13.0, lng=77.7))
    stops = msg["intent"]["fulfillment"]["stops"]
    assert stops[0]["type"] == "START" and stops[1]["location"]["gps"].startswith("13.0")
    payload = {
        "context": {"transaction_id": "t1"},
        "message": {"catalog": {"providers": [{
            "id": "ny", "descriptor": {"name": "Namma Yatri"},
            "fulfillments": [{"id": "f1", "vehicle": {"category": "AUTO_RICKSHAW"}}],
            "items": [{"id": "i1", "fulfillment_ids": ["f1"], "price": {"value": "142.0"}}],
        }]}},
    }
    items = parse_on_search(payload)
    assert items[0].vehicle_class == "auto" and items[0].price == 142
    receive_callback("on_search", payload)  # no listener: stored without error


def test_ondc_callback_endpoint_acks(client):
    r = client.post("/ondc/on_search", json={"context": {"transaction_id": "zz"}, "message": {}})
    assert r.json()["message"]["ack"]["status"] == "ACK"
    assert client.post("/ondc/search", json={}).status_code == 404
