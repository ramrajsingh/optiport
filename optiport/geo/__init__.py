"""Geocoding, routing and city detection."""

from __future__ import annotations

import math
import re
from datetime import datetime

import httpx

from optiport.config import Settings
from optiport.models import Location, Route

# ---------------------------------------------------------------- cities

# Rough bounding boxes (lat_min, lat_max, lng_min, lng_max).
CITY_BOXES: dict[str, tuple[float, float, float, float]] = {
    "bengaluru": (12.70, 13.30, 77.30, 77.90),
    "mumbai": (18.85, 19.35, 72.75, 73.10),
    "delhi": (28.35, 28.90, 76.85, 77.45),
    "hyderabad": (17.20, 17.65, 78.20, 78.70),
    "chennai": (12.85, 13.25, 80.05, 80.35),
    "pune": (18.40, 18.70, 73.70, 74.05),
    "kolkata": (22.40, 22.70, 88.20, 88.50),
}


def detect_city(loc: Location) -> str:
    for city, (a, b, c, d) in CITY_BOXES.items():
        if a <= loc.lat <= b and c <= loc.lng <= d:
            return city
    return "default"


# ---------------------------------------------------------------- distance

def haversine_km(a: Location, b: Location) -> float:
    r = 6371.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp = p2 - p1
    dl = math.radians(b.lng - a.lng)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


# Average city car speed (km/h) by hour of day, used when no live router.
_HOURLY_SPEED = [
    32, 34, 35, 35, 34, 30, 26, 22, 17, 16, 18, 20,
    21, 21, 20, 19, 18, 15, 14, 15, 18, 22, 26, 30,
]
DETOUR_FACTOR = 1.35


URBAN_KM = 8.0  # beyond this, longer trips are assumed to use arterial roads/highways


def offline_route(a: Location, b: Location, when: datetime) -> Route:
    dist = haversine_km(a, b) * DETOUR_FACTOR
    city_speed = _HOURLY_SPEED[when.hour]
    arterial_speed = min(city_speed * 2.2, 55)
    urban = min(dist, URBAN_KM)
    hours = urban / city_speed + max(0.0, dist - URBAN_KM) / arterial_speed
    return Route(distance_km=round(dist, 2), duration_min=round(hours * 60, 1), source="offline")


# ---------------------------------------------------------------- geocoding

_LATLNG = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

# Tiny built-in gazetteer so the app and tests work offline for common places.
GAZETTEER: dict[str, tuple[float, float, str]] = {
    "koramangala": (12.9352, 77.6245, "Koramangala, Bengaluru"),
    "indiranagar": (12.9719, 77.6412, "Indiranagar, Bengaluru"),
    "mg road": (12.9756, 77.6050, "MG Road, Bengaluru"),
    "whitefield": (12.9698, 77.7500, "Whitefield, Bengaluru"),
    "electronic city": (12.8452, 77.6602, "Electronic City, Bengaluru"),
    "hsr layout": (12.9116, 77.6474, "HSR Layout, Bengaluru"),
    "jayanagar": (12.9250, 77.5938, "Jayanagar, Bengaluru"),
    "majestic": (12.9767, 77.5713, "Majestic (KSR), Bengaluru"),
    "hebbal": (13.0358, 77.5970, "Hebbal, Bengaluru"),
    "kempegowda airport": (13.1986, 77.7066, "Kempegowda International Airport, Bengaluru"),
    "bengaluru airport": (13.1986, 77.7066, "Kempegowda International Airport, Bengaluru"),
    "blr airport": (13.1986, 77.7066, "Kempegowda International Airport, Bengaluru"),
    "bandra": (19.0596, 72.8295, "Bandra, Mumbai"),
    "andheri": (19.1136, 72.8697, "Andheri, Mumbai"),
    "mumbai airport": (19.0896, 72.8656, "Chhatrapati Shivaji Maharaj Intl Airport, Mumbai"),
    "connaught place": (28.6315, 77.2167, "Connaught Place, New Delhi"),
    "delhi airport": (28.5562, 77.1000, "Indira Gandhi Intl Airport, New Delhi"),
    "hitech city": (17.4435, 78.3772, "HITEC City, Hyderabad"),
}


class GeocodeError(Exception):
    pass


class Geocoder:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self.client = client or httpx.AsyncClient(
            timeout=settings.http_timeout_s, headers={"User-Agent": settings.user_agent}
        )
        self._cache: dict[str, Location] = {}

    async def geocode(self, place: Location | str) -> Location:
        if isinstance(place, Location):
            return place
        m = _LATLNG.match(place)
        if m:
            return Location(lat=float(m.group(1)), lng=float(m.group(2)), label=place, query=place)
        key = place.strip().lower()
        if key in self._cache:
            return self._cache[key]
        loc = self._from_gazetteer(key)
        if loc is None and self.s.geocoder != "offline":
            try:
                if self.s.geocoder == "google" and self.s.google_maps_api_key:
                    loc = await self._google(place)
                else:
                    loc = await self._nominatim(place)
            except httpx.HTTPError as e:
                raise GeocodeError(f"geocoding failed for {place!r}: {e}") from e
        if loc is None:
            raise GeocodeError(f"could not find {place!r}")
        loc.query = place
        self._cache[key] = loc
        return loc

    @staticmethod
    def _from_gazetteer(key: str) -> Location | None:
        k = key.split(",")[0].strip()
        for name, (lat, lng, label) in GAZETTEER.items():
            if k == name or k.removesuffix(" bengaluru").strip() == name:
                return Location(lat=lat, lng=lng, label=label)
        return None

    async def _nominatim(self, q: str) -> Location | None:
        r = await self.client.get(
            f"{self.s.nominatim_url}/search",
            params={"q": q, "format": "jsonv2", "limit": 1, "countrycodes": "in"},
        )
        r.raise_for_status()
        data = r.json()
        if not data:
            return None
        d = data[0]
        return Location(lat=float(d["lat"]), lng=float(d["lon"]), label=d.get("display_name", q))

    async def _google(self, q: str) -> Location | None:
        r = await self.client.get(
            "https://maps.googleapis.com/maps/api/geocode/json",
            params={"address": q, "region": "in", "key": self.s.google_maps_api_key},
        )
        r.raise_for_status()
        res = r.json().get("results") or []
        if not res:
            return None
        g = res[0]
        loc = g["geometry"]["location"]
        return Location(lat=loc["lat"], lng=loc["lng"], label=g.get("formatted_address", q))


class Router:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self.client = client or httpx.AsyncClient(
            timeout=settings.http_timeout_s, headers={"User-Agent": settings.user_agent}
        )

    async def route(self, a: Location, b: Location, when: datetime) -> tuple[Route, list[str]]:
        """Return a route and any warnings. Never raises: falls back to the offline model."""
        warnings: list[str] = []
        if self.s.router != "offline":
            try:
                if self.s.router == "google" and self.s.google_maps_api_key:
                    return await self._google(a, b, when), warnings
                r = await self._osrm(a, b)
                # OSRM ignores traffic: scale duration by the time-of-day model.
                off = offline_route(a, b, when)
                free_flow = r.distance_km / _HOURLY_SPEED[3] * 60
                factor = max(1.0, off.duration_min / max(free_flow, 0.1)) if free_flow else 1.0
                r.duration_min = round(r.duration_min * factor, 1)
                return r, warnings
            except (httpx.HTTPError, KeyError, ValueError, IndexError) as e:
                warnings.append(f"router unavailable ({type(e).__name__}); using offline estimate")
        return offline_route(a, b, when), warnings

    async def _osrm(self, a: Location, b: Location) -> Route:
        url = f"{self.s.osrm_url}/route/v1/driving/{a.lng},{a.lat};{b.lng},{b.lat}"
        r = await self.client.get(url, params={"overview": "false"})
        r.raise_for_status()
        rt = r.json()["routes"][0]
        return Route(distance_km=round(rt["distance"] / 1000, 2), duration_min=round(rt["duration"] / 60, 1), source="osrm")

    async def _google(self, a: Location, b: Location, when: datetime) -> Route:
        r = await self.client.post(
            "https://routes.googleapis.com/directions/v2:computeRoutes",
            headers={
                "X-Goog-Api-Key": self.s.google_maps_api_key or "",
                "X-Goog-FieldMask": "routes.distanceMeters,routes.duration",
            },
            json={
                "origin": {"location": {"latLng": {"latitude": a.lat, "longitude": a.lng}}},
                "destination": {"location": {"latLng": {"latitude": b.lat, "longitude": b.lng}}},
                "travelMode": "DRIVE",
                "routingPreference": "TRAFFIC_AWARE",
            },
        )
        r.raise_for_status()
        rt = r.json()["routes"][0]
        secs = float(str(rt["duration"]).rstrip("s"))
        return Route(distance_km=round(rt["distanceMeters"] / 1000, 2), duration_min=round(secs / 60, 1), source="google")
