import pytest

from optiport.geo import GeocodeError
from optiport.models import Location, Optimize, QuoteSource, RideOption, TripRequest, VehicleClass
from optiport.orchestrator import CompareError
from optiport.ranking import rank


async def test_compare_airport_trip(orch, weekday_evening):
    res = await orch.compare(TripRequest(pickup="Koramangala", drop="Kempegowda Airport",
                                         optimize=Optimize.cheapest, depart_at=weekday_evening))
    assert res.city == "bengaluru"
    assert res.route.source == "offline"
    assert 30 < res.route.distance_km < 55
    assert {o.provider for o in res.options} == {"uber", "ola", "nammayatri", "rapido", "quickride"}
    # cheapest mode → recommended is the cheapest option
    assert res.recommended.fare_estimate == min(o.fare_estimate for o in res.options)
    assert res.badges.cheapest == res.recommended.id
    cab = next(o for o in res.options if o.product == "Uber Go")
    assert "Includes airport access fee" in cab.notes
    assert all(o.source == QuoteSource.estimate for o in res.options)


async def test_fastest_mode_prefers_low_total_time(orch, weekday_evening):
    res = await orch.compare(TripRequest(pickup="Indiranagar", drop="MG Road", optimize=Optimize.fastest,
                                         depart_at=weekday_evening))
    fastest = min(o.total_time_min for o in res.options)
    assert res.recommended.total_time_min == fastest


async def test_luggage_and_group_filters(orch, sunday_noon):
    res = await orch.compare(TripRequest(pickup="Indiranagar", drop="Whitefield", passengers=4, luggage=True,
                                         depart_at=sunday_noon))
    classes = {o.vehicle_class for o in res.options}
    assert VehicleClass.bike not in classes
    assert VehicleClass.auto not in classes
    assert VehicleClass.carpool not in classes
    assert VehicleClass.suv in classes


async def test_carpool_priced_per_seat(orch, sunday_noon):
    one = await orch.compare(TripRequest(pickup="Indiranagar", drop="Whitefield", depart_at=sunday_noon,
                                         providers=["quickride"]))
    two = await orch.compare(TripRequest(pickup="Indiranagar", drop="Whitefield", depart_at=sunday_noon,
                                         providers=["quickride"], passengers=2))
    assert two.options[0].fare_estimate == one.options[0].fare_estimate * 2


async def test_lat_lng_input_and_provider_filter(orch, sunday_noon):
    res = await orch.compare(TripRequest(pickup="12.9719,77.6412", drop=Location(lat=12.9698, lng=77.75),
                                         providers=["nammayatri"], depart_at=sunday_noon))
    assert {o.provider for o in res.options} == {"nammayatri"}


async def test_same_place_rejected(orch):
    with pytest.raises(CompareError):
        await orch.compare(TripRequest(pickup="Koramangala", drop="Koramangala"))


async def test_unknown_place_offline(orch):
    with pytest.raises(GeocodeError):
        await orch.compare(TripRequest(pickup="Nowhere-ville 123", drop="Koramangala"))


async def test_calibration_feeds_estimates(orch, store, sunday_noon):
    trip = TripRequest(pickup="Indiranagar", drop="Whitefield", depart_at=sunday_noon, providers=["ola"])
    before = {o.product: o.fare_estimate for o in (await orch.compare(trip)).options}
    for _ in range(3):
        store.add_feedback("ola", "Ola Mini", "bengaluru", estimate=100, actual=120)
    after = {o.product: o.fare_estimate for o in (await orch.compare(trip)).options}
    assert after["Ola Mini"] == pytest.approx(before["Ola Mini"] * 1.2, rel=0.01)


def _opt(i, fare, time, conf=0.6):
    return RideOption(id=str(i), provider="p", provider_name="P", product=f"P{i}", vehicle_class=VehicleClass.mini,
                      fare_low=fare, fare_high=fare, fare_estimate=fare, pickup_eta_min=1,
                      trip_duration_min=time - 1, total_time_min=time, distance_km=5, confidence=conf)


def test_rank_badges_and_pareto():
    opts = [_opt(1, 100, 40), _opt(2, 300, 20), _opt(3, 200, 30), _opt(4, 350, 45)]
    ranked, badges = rank(opts, Optimize.balanced)
    assert badges.cheapest == "1" and badges.fastest == "2"
    by_id = {o.id: o for o in ranked}
    assert by_id["4"].pareto is False  # dominated by everything
    assert all(by_id[i].pareto for i in ("1", "2", "3"))
    assert ranked[-1].id == "4"


def test_rank_modes_flip():
    opts = [_opt(1, 100, 60), _opt(2, 400, 15)]
    assert rank(opts, Optimize.cheapest)[0][0].id == "1"
    assert rank([_opt(1, 100, 60), _opt(2, 400, 15)], Optimize.fastest)[0][0].id == "2"
