"""Provider adapter contract."""

from __future__ import annotations

import hashlib
from abc import ABC
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

import httpx

from optiport.booking.deeplinks import build_deeplink
from optiport.config import Settings
from optiport.models import Location, QuoteSource, RideOption, Route
from optiport.pricing import CityCard, Product, estimate_fare, pickup_eta, trip_duration


@dataclass
class QuoteContext:
    pickup: Location
    drop: Location
    route: Route
    when: datetime
    city: str
    card: CityCard
    airport_trip: bool
    calibration: Callable[[str, str], float] = lambda provider, city: 1.0


class BookingNotSupported(Exception):
    """Provider has no booking channel wired up; use the deep link."""


def option_id(provider: str, product: str, ctx: QuoteContext) -> str:
    raw = f"{provider}|{product}|{ctx.pickup.lat:.5f},{ctx.pickup.lng:.5f}|{ctx.drop.lat:.5f},{ctx.drop.lng:.5f}|{ctx.when:%Y%m%d%H%M}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


class Provider(ABC):
    key: str = ""
    name: str = ""
    # How the provider can be booked: "deeplink" (Stage 2), "ondc"/"api" (Stage 3).
    booking_channels: tuple[str, ...] = ("deeplink",)

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self.client = client

    @property
    def live_enabled(self) -> bool:
        return False

    def products(self, ctx: QuoteContext) -> list[Product]:
        return ctx.card.for_provider(self.key)

    def estimate(self, product: Product, ctx: QuoteContext) -> RideOption:
        fq = estimate_fare(
            product,
            ctx.route,
            ctx.when,
            airport_trip=ctx.airport_trip,
            calibration=ctx.calibration(self.key, ctx.city),
        )
        eta = pickup_eta(product, ctx.when)
        dur = trip_duration(product, ctx.route, ctx.when)
        return RideOption(
            id=option_id(self.key, product.product, ctx),
            provider=self.key,
            provider_name=self.name,
            product=product.product,
            vehicle_class=product.vehicle_class,
            fare_low=fq.low,
            fare_high=fq.high,
            fare_estimate=fq.estimate,
            pickup_eta_min=eta,
            trip_duration_min=dur,
            total_time_min=round(eta + dur, 1),
            distance_km=ctx.route.distance_km,
            surge_multiplier=fq.surge,
            source=QuoteSource.estimate,
            confidence=0.65 if fq.surge < 1.2 else 0.5,
            deeplink=build_deeplink(self.key, ctx.pickup, ctx.drop, product),
            notes=fq.notes,
        )

    async def live_quotes(self, ctx: QuoteContext) -> list[RideOption]:
        """Override in adapters that have a documented live-quote API."""
        return []

    async def quote(self, ctx: QuoteContext) -> tuple[list[RideOption], list[str]]:
        """Estimates for every product, replaced by live quotes where available."""
        warnings: list[str] = []
        options = {p.product: self.estimate(p, ctx) for p in self.products(ctx)}
        if self.live_enabled:
            try:
                for live in await self.live_quotes(ctx):
                    options[live.product] = live
            except (httpx.HTTPError, KeyError, ValueError) as e:
                warnings.append(f"{self.name}: live quotes failed ({type(e).__name__}); showing estimates")
        return list(options.values()), warnings
