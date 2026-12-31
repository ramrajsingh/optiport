"""Stage 2: hand-off links that open each provider's app with the trip filled in.

Uber's universal link format is publicly documented. The others are best-effort
templates that MUST be verified on a device before launch (see docs/SPEC.md §12);
where no prefill format is known we link to the provider's app landing page.
"""

from __future__ import annotations

from urllib.parse import urlencode

from optiport.models import Location, VehicleClass

# provider -> (verified?, builder)
VERIFIED = {"uber": True, "ola": False, "nammayatri": False, "rapido": False, "quickride": False}

_OLA_CATEGORY = {
    VehicleClass.bike: "bike",
    VehicleClass.auto: "auto",
    VehicleClass.mini: "mini",
    VehicleClass.sedan: "prime",
    VehicleClass.suv: "suv",
}


def _uber(p: Location, d: Location) -> str:
    q = {
        "action": "setPickup",
        "pickup[latitude]": p.lat,
        "pickup[longitude]": p.lng,
        "pickup[nickname]": p.label or "Pickup",
        "dropoff[latitude]": d.lat,
        "dropoff[longitude]": d.lng,
        "dropoff[nickname]": d.label or "Drop",
    }
    return "https://m.uber.com/ul/?" + urlencode(q)


def _ola(p: Location, d: Location, vc: VehicleClass | None) -> str:
    q = {"lat": p.lat, "lng": p.lng, "drop_lat": d.lat, "drop_lng": d.lng}
    if vc in _OLA_CATEGORY:
        q["category"] = _OLA_CATEGORY[vc]
    return "https://book.olacabs.com/?" + urlencode(q)


LANDING = {
    "nammayatri": "https://nammayatri.in/",
    "rapido": "https://www.rapido.bike/",
    "quickride": "https://www.quickride.in/",
}


def build_deeplink(provider: str, pickup: Location, drop: Location, product=None) -> str | None:
    vc = getattr(product, "vehicle_class", None)
    if provider == "uber":
        return _uber(pickup, drop)
    if provider == "ola":
        return _ola(pickup, drop, vc)
    return LANDING.get(provider)
