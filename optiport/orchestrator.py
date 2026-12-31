"""compare(): geocode → route → fan out to providers → filter → rank."""

from __future__ import annotations

import asyncio
from datetime import datetime

import httpx

from optiport.config import IST, Settings, get_settings
from optiport.geo import Geocoder, Router, detect_city, haversine_km
from optiport.models import CLASS_CAPACITY, CompareResult, RideOption, TripRequest, VehicleClass
from optiport.pricing import load_city
from optiport.providers import Provider, QuoteContext, all_providers
from optiport.ranking import rank


class CompareError(ValueError):
    pass


class Orchestrator:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        geocoder: Geocoder | None = None,
        router: Router | None = None,
        providers: list[Provider] | None = None,
        calibration=None,
    ):
        self.s = settings or get_settings()
        client = httpx.AsyncClient(timeout=self.s.http_timeout_s, headers={"User-Agent": self.s.user_agent})
        self.geocoder = geocoder or Geocoder(self.s, client)
        self.router = router or Router(self.s, client)
        self.providers = providers or all_providers(self.s)
        self.calibration = calibration or (lambda provider, city: 1.0)
        self._options: dict[str, RideOption] = {}  # last-seen options by id, for booking
        self._trips: dict[str, TripRequest] = {}  # option id -> resolved trip, for re-quoting

    def get_option(self, option_id: str) -> RideOption | None:
        return self._options.get(option_id)

    async def requote(self, option: RideOption) -> RideOption | None:
        """Fresh quote for the same provider/product, departing now."""
        trip = self._trips.get(option.id)
        if trip is None:
            return None
        res = await self.compare(trip.model_copy(update={"depart_at": None, "providers": [option.provider]}))
        return next((o for o in res.options if o.product == option.product), None)

    async def compare(self, trip: TripRequest) -> CompareResult:
        pickup, drop = await asyncio.gather(self.geocoder.geocode(trip.pickup), self.geocoder.geocode(trip.drop))
        if haversine_km(pickup, drop) < 0.2:
            raise CompareError("pickup and drop are the same place")
        when = trip.depart_at or datetime.now(IST)
        if when.tzinfo is None:
            when = when.replace(tzinfo=IST)
        else:
            when = when.astimezone(IST)
        city = trip.city or detect_city(pickup)
        card = load_city(city)
        route, warnings = await self.router.route(pickup, drop, when)
        airport = any(a.contains(pickup) or a.contains(drop) for a in card.airports)
        ctx = QuoteContext(
            pickup=pickup, drop=drop, route=route, when=when, city=city,
            card=card, airport_trip=airport, calibration=self.calibration,
        )

        providers = [p for p in self.providers if not trip.providers or p.key in trip.providers]
        results = await asyncio.gather(
            *(asyncio.wait_for(p.quote(ctx), timeout=self.s.provider_timeout_s + 1) for p in providers),
            return_exceptions=True,
        )
        options: list[RideOption] = []
        for p, res in zip(providers, results):
            if isinstance(res, BaseException):
                warnings.append(f"{p.name}: unavailable ({type(res).__name__})")
                continue
            opts, warns = res
            options.extend(opts)
            warnings.extend(warns)

        options = [self._per_seat(o, trip.passengers) for o in options if self._allowed(o, trip)]
        if not options:
            warnings.append("no ride options match the filters")
        ranked, badges = rank(options, trip.optimize)
        resolved = trip.model_copy(update={"pickup": pickup, "drop": drop, "city": city})
        for o in ranked:
            self._options[o.id] = o
            self._trips[o.id] = resolved
        if city == "default":
            warnings.append("city not recognised; using generic India rate cards")
        if any(o.source.value == "estimate" for o in ranked):
            warnings.append("estimated fares are approximate; the app shows the final price")
        return CompareResult(
            pickup=pickup, drop=drop, depart_at=when, city=city, optimize=trip.optimize,
            route=route, options=ranked, recommended=ranked[0] if ranked else None,
            badges=badges, warnings=warnings,
        )

    @staticmethod
    def _per_seat(o: RideOption, passengers: int) -> RideOption:
        """Carpool is priced per seat; everything else per vehicle."""
        if o.vehicle_class != VehicleClass.carpool or passengers == 1:
            return o
        return o.model_copy(update={
            "fare_low": o.fare_low * passengers,
            "fare_high": o.fare_high * passengers,
            "fare_estimate": o.fare_estimate * passengers,
            "notes": [*o.notes, f"Price for {passengers} seats"],
        })

    @staticmethod
    def _allowed(o: RideOption, trip: TripRequest) -> bool:
        if trip.vehicle_classes and o.vehicle_class not in trip.vehicle_classes:
            return False
        if CLASS_CAPACITY[o.vehicle_class] < trip.passengers:
            return False
        if trip.luggage and o.vehicle_class in (VehicleClass.bike, VehicleClass.carpool):
            return False
        return True
