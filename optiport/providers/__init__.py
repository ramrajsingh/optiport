"""Provider adapters: Uber, Ola, Namma Yatri, Rapido, Quick Ride."""

from __future__ import annotations

import hashlib

import httpx

from optiport.config import Settings
from optiport.models import QuoteSource, RideOption
from optiport.pricing import pickup_eta, trip_duration
from optiport.providers.base import BookingNotSupported, Provider, QuoteContext, option_id

__all__ = ["Provider", "QuoteContext", "BookingNotSupported", "all_providers", "PROVIDER_CLASSES"]


class UberProvider(Provider):
    key = "uber"
    name = "Uber"
    booking_channels = ("deeplink", "api")

    @property
    def live_enabled(self) -> bool:
        return bool(self.s.uber_server_token)

    async def live_quotes(self, ctx: QuoteContext) -> list[RideOption]:
        """Uber Rides API price estimates (requires an approved server token)."""
        client = self.client or httpx.AsyncClient(timeout=self.s.provider_timeout_s)
        r = await client.get(
            "https://api.uber.com/v1.2/estimates/price",
            params={
                "start_latitude": ctx.pickup.lat,
                "start_longitude": ctx.pickup.lng,
                "end_latitude": ctx.drop.lat,
                "end_longitude": ctx.drop.lng,
            },
            headers={"Authorization": f"Token {self.s.uber_server_token}", "Accept-Language": "en_US"},
        )
        r.raise_for_status()
        by_name = {p.product.lower(): p for p in self.products(ctx)}
        out: list[RideOption] = []
        for price in r.json().get("prices", []):
            if price.get("low_estimate") is None:
                continue
            name = price["display_name"]
            prod = by_name.get(name.lower()) or by_name.get(f"uber {name}".lower())
            if prod is None:
                continue
            base = self.estimate(prod, ctx)
            eta = pickup_eta(prod, ctx.when)
            dur = round(price.get("duration", base.trip_duration_min * 60) / 60, 1)
            out.append(
                base.model_copy(
                    update={
                        "id": option_id(self.key, prod.product, ctx),
                        "fare_low": int(price["low_estimate"]),
                        "fare_high": int(price["high_estimate"]),
                        "fare_estimate": int(round((price["low_estimate"] + price["high_estimate"]) / 2)),
                        "surge_multiplier": float(price.get("surge_multiplier", 1.0)),
                        "trip_duration_min": dur,
                        "total_time_min": round(eta + dur, 1),
                        "source": QuoteSource.live,
                        "confidence": 0.95,
                        "notes": [],
                    }
                )
            )
        return out


class OlaProvider(Provider):
    key = "ola"
    name = "Ola"
    # Ola's partner API is restricted; estimates + deep link until access is granted.


class NammaYatriProvider(Provider):
    key = "nammayatri"
    name = "Namma Yatri"
    booking_channels = ("deeplink", "ondc")

    @property
    def live_enabled(self) -> bool:
        # Live quotes arrive via ONDC on_search callbacks (Stage 3, optiport.booking.ondc).
        return bool(self.s.booking_enabled and self.s.ondc_gateway_url and self.s.ondc_subscriber_id)

    async def live_quotes(self, ctx: QuoteContext) -> list[RideOption]:
        from optiport.booking.ondc import OndcClient

        client = OndcClient(self.s)
        catalog = await client.search_and_collect(ctx.pickup, ctx.drop, wait_s=self.s.provider_timeout_s)
        by_class = {p.vehicle_class.value: p for p in self.products(ctx)}
        out: list[RideOption] = []
        for item in catalog:
            prod = by_class.get(item.vehicle_class)
            if prod is None:
                continue
            base = self.estimate(prod, ctx)
            out.append(
                base.model_copy(
                    update={
                        "id": hashlib.sha1(f"{base.id}|{item.bpp_id}|{item.item_id}".encode()).hexdigest()[:12],
                        "booking_ref": item.booking_ref(),
                        "fare_low": item.price,
                        "fare_high": item.price,
                        "fare_estimate": item.price,
                        "source": QuoteSource.live,
                        "confidence": 0.9,
                        "notes": [f"Live ONDC quote from {item.provider_name}"],
                    }
                )
            )
        return out


class RapidoProvider(Provider):
    key = "rapido"
    name = "Rapido"


class QuickRideProvider(Provider):
    key = "quickride"
    name = "Quick Ride"

    def estimate(self, product, ctx):
        opt = super().estimate(product, ctx)
        # Carpool depends on a match existing: lower confidence.
        return opt.model_copy(update={"confidence": 0.4})


PROVIDER_CLASSES: dict[str, type[Provider]] = {
    c.key: c for c in (UberProvider, OlaProvider, NammaYatriProvider, RapidoProvider, QuickRideProvider)
}


def all_providers(settings: Settings, client: httpx.AsyncClient | None = None) -> list[Provider]:
    return [cls(settings, client) for cls in PROVIDER_CLASSES.values()]
