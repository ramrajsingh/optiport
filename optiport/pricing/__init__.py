"""Rate cards, fare engine, surge and pickup-ETA models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import yaml

from optiport.geo import haversine_km
from optiport.models import Location, Route, VehicleClass

RATECARD_DIR = Path(__file__).resolve().parent.parent / "data" / "ratecards"


@dataclass
class Product:
    provider: str
    product: str
    vehicle_class: VehicleClass
    base_fare: float = 0
    base_km: float = 0
    per_km: float = 0
    per_min: float = 0
    min_fare: float = 0
    booking_fee: float = 0
    pickup_charge: float = 0
    airport_fee: float = 0
    night_multiplier: float = 1.0
    surge_elasticity: float = 1.0
    spread: float = 0.15
    eta_offset_min: float = 0
    enabled: bool = True
    notes: list[str] = field(default_factory=list)


@dataclass
class Airport:
    name: str
    lat: float
    lng: float
    radius_km: float = 3.0

    def contains(self, loc: Location) -> bool:
        return haversine_km(Location(lat=self.lat, lng=self.lng), loc) <= self.radius_km


@dataclass
class CityCard:
    city: str
    products: list[Product]
    airports: list[Airport]

    def for_provider(self, provider: str) -> list[Product]:
        return [p for p in self.products if p.provider == provider and p.enabled]


def _load(path: Path) -> dict:
    with path.open() as f:
        return yaml.safe_load(f) or {}


def _product(d: dict) -> Product:
    d = dict(d)
    d["vehicle_class"] = VehicleClass(d["vehicle_class"])
    d["notes"] = list(d.get("notes") or [])
    return Product(**d)


@lru_cache
def load_city(city: str, directory: str | None = None) -> CityCard:
    """Load the default card, then overlay the city's own file if it exists."""
    base_dir = Path(directory) if directory else RATECARD_DIR
    base = _load(base_dir / "default.yaml")
    products = {(p["provider"], p["product"]): p for p in base.get("products", [])}
    airports = list(base.get("airports", []))
    city_file = base_dir / f"{city}.yaml"
    if city != "default" and city_file.exists():
        over = _load(city_file)
        for p in over.get("products", []):
            products[(p["provider"], p["product"])] = p
        airports += over.get("airports", [])
    return CityCard(
        city=city,
        products=[_product(p) for p in products.values()],
        airports=[Airport(**a) for a in airports],
    )


# ---------------------------------------------------------------- models

# Demand curve by hour (weekday). 1.0 = no surge.
WEEKDAY_SURGE = [
    1.1, 1.1, 1.0, 1.0, 1.0, 1.05, 1.1, 1.25, 1.45, 1.5, 1.3, 1.1,
    1.05, 1.05, 1.05, 1.1, 1.2, 1.4, 1.6, 1.55, 1.35, 1.2, 1.15, 1.1,
]
WEEKEND_SURGE = [
    1.15, 1.15, 1.05, 1.0, 1.0, 1.0, 1.0, 1.0, 1.05, 1.1, 1.15, 1.2,
    1.2, 1.15, 1.1, 1.1, 1.15, 1.25, 1.35, 1.4, 1.4, 1.35, 1.3, 1.2,
]

BASE_ETA_MIN = {
    VehicleClass.bike: 3,
    VehicleClass.auto: 4,
    VehicleClass.mini: 5,
    VehicleClass.sedan: 6,
    VehicleClass.suv: 8,
    VehicleClass.shared: 7,
    VehicleClass.carpool: 12,
}

# Trip-duration multiplier vs a car, (off-peak, peak).
CLASS_SPEED_FACTOR = {
    VehicleClass.bike: (0.9, 0.75),
    VehicleClass.auto: (1.05, 0.95),
    VehicleClass.mini: (1.0, 1.0),
    VehicleClass.sedan: (1.0, 1.0),
    VehicleClass.suv: (1.02, 1.03),
    VehicleClass.shared: (1.25, 1.3),
    VehicleClass.carpool: (1.1, 1.15),
}


def is_night(when: datetime) -> bool:
    return when.hour >= 22 or when.hour < 5


def is_peak(when: datetime) -> bool:
    return when.weekday() < 5 and (8 <= when.hour <= 10 or 17 <= when.hour <= 20)


def surge_for(when: datetime, elasticity: float) -> float:
    curve = WEEKEND_SURGE if when.weekday() >= 5 else WEEKDAY_SURGE
    return round(1 + (curve[when.hour] - 1) * elasticity, 2)


def pickup_eta(product: Product, when: datetime) -> float:
    eta = BASE_ETA_MIN[product.vehicle_class] * (1.4 if is_peak(when) else 1.0)
    if is_night(when) and product.vehicle_class != VehicleClass.bike:
        eta *= 1.2
    return round(max(1.0, eta + product.eta_offset_min), 1)


def trip_duration(product: Product, route: Route, when: datetime) -> float:
    off, peak = CLASS_SPEED_FACTOR[product.vehicle_class]
    return round(route.duration_min * (peak if is_peak(when) else off), 1)


@dataclass
class FareQuote:
    low: int
    high: int
    estimate: int
    surge: float
    notes: list[str]


def estimate_fare(
    product: Product,
    route: Route,
    when: datetime,
    *,
    airport_trip: bool = False,
    calibration: float = 1.0,
) -> FareQuote:
    notes: list[str] = list(product.notes)
    km = max(0.0, route.distance_km - product.base_km)
    fare = product.base_fare + product.per_km * km + product.per_min * route.duration_min
    fare = max(fare, product.min_fare)
    surge = surge_for(when, product.surge_elasticity)
    fare *= surge
    if surge >= 1.2:
        notes.append(f"Demand pricing likely (~{surge}x)")
    if is_night(when) and product.night_multiplier > 1:
        fare *= product.night_multiplier
        notes.append(f"Night charges ({product.night_multiplier}x) apply")
    fare += product.booking_fee + product.pickup_charge
    if airport_trip and product.airport_fee:
        fare += product.airport_fee
        notes.append("Includes airport access fee")
    fare *= calibration
    return FareQuote(
        low=int(round(fare * (1 - product.spread))),
        high=int(round(fare * (1 + product.spread))),
        estimate=int(round(fare)),
        surge=surge,
        notes=notes,
    )
