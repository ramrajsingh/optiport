"""Domain models shared by every layer."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, field_validator


class Optimize(str, Enum):
    cheapest = "cheapest"
    fastest = "fastest"
    balanced = "balanced"


class VehicleClass(str, Enum):
    bike = "bike"
    auto = "auto"
    mini = "mini"
    sedan = "sedan"
    suv = "suv"
    shared = "shared"
    carpool = "carpool"


# Seats a passenger can book per vehicle class.
CLASS_CAPACITY: dict[VehicleClass, int] = {
    VehicleClass.bike: 1,
    VehicleClass.auto: 3,
    VehicleClass.mini: 4,
    VehicleClass.sedan: 4,
    VehicleClass.suv: 6,
    VehicleClass.shared: 2,
    VehicleClass.carpool: 3,
}


class QuoteSource(str, Enum):
    live = "live"
    estimate = "estimate"


class Location(BaseModel):
    lat: float
    lng: float
    label: str | None = None
    query: str | None = None

    @field_validator("lat")
    @classmethod
    def _lat(cls, v: float) -> float:
        if not -90 <= v <= 90:
            raise ValueError("lat out of range")
        return v

    @field_validator("lng")
    @classmethod
    def _lng(cls, v: float) -> float:
        if not -180 <= v <= 180:
            raise ValueError("lng out of range")
        return v


class TripRequest(BaseModel):
    pickup: Location | str
    drop: Location | str
    depart_at: datetime | None = None
    optimize: Optimize = Optimize.balanced
    passengers: int = Field(default=1, ge=1, le=6)
    luggage: bool = False
    vehicle_classes: list[VehicleClass] | None = None
    providers: list[str] | None = None
    city: str | None = None


class Route(BaseModel):
    distance_km: float
    duration_min: float
    source: str  # osrm | google | offline


class RideOption(BaseModel):
    id: str
    provider: str
    provider_name: str
    product: str
    vehicle_class: VehicleClass
    fare_low: int
    fare_high: int
    fare_estimate: int
    currency: str = "INR"
    pickup_eta_min: float
    trip_duration_min: float
    total_time_min: float
    distance_km: float
    surge_multiplier: float = 1.0
    source: QuoteSource = QuoteSource.estimate
    confidence: float = 0.6
    deeplink: str | None = None
    # Channel data needed to book this exact quote (e.g. ONDC bpp/item/transaction ids).
    booking_ref: dict | None = None
    notes: list[str] = Field(default_factory=list)
    score: float | None = None
    pareto: bool = False


class Badges(BaseModel):
    cheapest: str | None = None
    fastest: str | None = None
    best_value: str | None = None


class CompareResult(BaseModel):
    pickup: Location
    drop: Location
    depart_at: datetime
    city: str
    optimize: Optimize
    route: Route
    options: list[RideOption]
    recommended: RideOption | None
    badges: Badges
    warnings: list[str] = Field(default_factory=list)
