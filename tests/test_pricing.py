from datetime import datetime

from optiport.config import IST
from optiport.models import Route, VehicleClass
from optiport.pricing import Product, estimate_fare, is_night, load_city, pickup_eta, surge_for


def _prod(**kw) -> Product:
    base = dict(provider="x", product="X", vehicle_class=VehicleClass.mini, base_fare=50, per_km=10, per_min=1,
                min_fare=80, spread=0.1, surge_elasticity=0.0)
    base.update(kw)
    return Product(**base)


NOON_SUN = datetime(2027, 1, 3, 12, 0, tzinfo=IST)


def test_basic_fare_formula():
    q = estimate_fare(_prod(), Route(distance_km=10, duration_min=20, source="t"), NOON_SUN)
    assert q.estimate == 50 + 100 + 20
    assert q.low < q.estimate < q.high


def test_min_fare_applies():
    q = estimate_fare(_prod(), Route(distance_km=1, duration_min=2, source="t"), NOON_SUN)
    assert q.estimate == 80


def test_base_km_included():
    q = estimate_fare(_prod(base_fare=36, base_km=2, per_km=18, per_min=0, min_fare=36),
                      Route(distance_km=5, duration_min=10, source="t"), NOON_SUN)
    assert q.estimate == 36 + 3 * 18


def test_night_multiplier_and_note():
    night = datetime(2026, 12, 31, 23, 30, tzinfo=IST)
    assert is_night(night)
    p = _prod(night_multiplier=1.5, min_fare=0)
    day = estimate_fare(p, Route(distance_km=10, duration_min=20, source="t"), NOON_SUN)
    nt = estimate_fare(p, Route(distance_km=10, duration_min=20, source="t"), night)
    assert nt.estimate == round(day.estimate * 1.5)
    assert any("Night" in n for n in nt.notes)


def test_surge_elasticity_zero_never_surges():
    peak = datetime(2026, 12, 31, 18, 0, tzinfo=IST)
    assert surge_for(peak, 0.0) == 1.0
    assert surge_for(peak, 1.0) > 1.3


def test_airport_fee_and_calibration():
    p = _prod(airport_fee=120)
    r = Route(distance_km=10, duration_min=20, source="t")
    plain = estimate_fare(p, r, NOON_SUN)
    airport = estimate_fare(p, r, NOON_SUN, airport_trip=True)
    assert airport.estimate == plain.estimate + 120
    cal = estimate_fare(p, r, NOON_SUN, calibration=1.1)
    assert cal.estimate == round(plain.estimate * 1.1)


def test_peak_eta_is_longer():
    p = _prod()
    peak = datetime(2026, 12, 31, 18, 0, tzinfo=IST)
    assert pickup_eta(p, peak) > pickup_eta(p, NOON_SUN)


def test_city_overlay_loads_all_providers():
    card = load_city("bengaluru")
    providers = {p.provider for p in card.products}
    assert providers == {"uber", "ola", "nammayatri", "rapido", "quickride"}
    assert any(a.name == "KIA" for a in card.airports)
    assert load_city("default").city == "default"
