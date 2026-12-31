"""Stage 3: ONDC / Beckn mobility client (Buyer App, "BAP" side).

Flow (all async — every call is ACKed, the real answer arrives on a callback):
    search  → on_search   (catalog: providers, items, prices)
    select  → on_select   (firm quote for one item)
    init    → on_init     (billing/payment terms)
    confirm → on_confirm  (order created, driver assignment follows)
    status / track / cancel → on_status / on_track / on_cancel

To go live you must register as a BAP on the ONDC registry (staging first),
host the callback endpoints (see optiport.api.app `/ondc/*`) on a public URL,
and sign every request with your ed25519 key (`pip install optiport[ondc]`).
This module builds spec-shaped payloads, signs them, and collects callbacks.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from optiport.config import Settings
from optiport.models import Location

DOMAIN = "ONDC:TRV10"  # mobility (ride hailing)
CORE_VERSION = "2.0.1"

# Callback inbox: transaction_id -> list of callback payloads.
_INBOX: dict[str, list[dict]] = {}
_EVENTS: dict[str, asyncio.Event] = {}


def receive_callback(action: str, payload: dict) -> None:
    """Called by the API's /ondc/{action} endpoints."""
    txn = payload.get("context", {}).get("transaction_id")
    if not txn:
        return
    _INBOX.setdefault(txn, []).append({"action": action, **payload})
    if txn in _EVENTS:
        _EVENTS[txn].set()


@dataclass
class CatalogItem:
    provider_id: str
    provider_name: str
    item_id: str
    vehicle_class: str  # mapped to optiport VehicleClass values
    price: int
    fulfillment_id: str | None = None


_CATEGORY_MAP = {"AUTO_RICKSHAW": "auto", "CAB": "mini", "SEDAN": "sedan", "SUV": "suv", "TWO_WHEELER": "bike"}


def parse_on_search(payload: dict) -> list[CatalogItem]:
    items: list[CatalogItem] = []
    catalog = payload.get("message", {}).get("catalog", {})
    for prov in catalog.get("providers", []):
        pname = prov.get("descriptor", {}).get("name", prov.get("id", "ONDC"))
        fulfillments = {f.get("id"): f for f in prov.get("fulfillments", [])}
        for it in prov.get("items", []):
            f_ids = it.get("fulfillment_ids") or []
            vehicle = (fulfillments.get(f_ids[0], {}) if f_ids else {}).get("vehicle", {})
            category = vehicle.get("category") or it.get("descriptor", {}).get("code", "")
            vc = _CATEGORY_MAP.get(str(category).upper())
            value = it.get("price", {}).get("value")
            if vc is None or value is None:
                continue
            items.append(CatalogItem(prov.get("id", ""), pname, it.get("id", ""), vc, int(float(value)), f_ids[0] if f_ids else None))
    return items


class OndcClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self.client = client or httpx.AsyncClient(timeout=settings.http_timeout_s)

    def context(self, action: str, transaction_id: str, bpp: dict | None = None) -> dict:
        ctx = {
            "domain": DOMAIN,
            "action": action,
            "version": CORE_VERSION,
            "bap_id": self.s.ondc_subscriber_id,
            "bap_uri": self.s.ondc_subscriber_url,
            "transaction_id": transaction_id,
            "message_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "ttl": "PT30S",
            "location": {"country": {"code": "IND"}, "city": {"code": "std:080"}},
        }
        if bpp:
            ctx.update(bpp_id=bpp["bpp_id"], bpp_uri=bpp["bpp_uri"])
        return ctx

    @staticmethod
    def search_message(pickup: Location, drop: Location) -> dict:
        return {
            "intent": {
                "fulfillment": {
                    "stops": [
                        {"type": "START", "location": {"gps": f"{pickup.lat:.6f}, {pickup.lng:.6f}"}},
                        {"type": "END", "location": {"gps": f"{drop.lat:.6f}, {drop.lng:.6f}"}},
                    ]
                },
                "payment": {"collected_by": "BPP"},
            }
        }

    # ------------------------------------------------------------ signing
    def auth_header(self, body: bytes, private_key_b64: str, unique_key_id: str) -> str:
        """Beckn HTTP signature: ed25519 over (created, expires, BLAKE2b-512 digest)."""
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("install optiport[ondc] for request signing") from e
        created = int(time.time())
        expires = created + 300
        digest = base64.b64encode(hashlib.blake2b(body, digest_size=64).digest()).decode()
        signing_string = f"(created): {created}\n(expires): {expires}\ndigest: BLAKE-512={digest}"
        key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_key_b64)[:32])
        sig = base64.b64encode(key.sign(signing_string.encode())).decode()
        key_id = f"{self.s.ondc_subscriber_id}|{unique_key_id}|ed25519"
        return (
            f'Signature keyId="{key_id}",algorithm="ed25519",created="{created}",'
            f'expires="{expires}",headers="(created) (expires) digest",signature="{sig}"'
        )

    async def _post(self, url: str, payload: dict) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json"}
        if self.s.ondc_signing_key and self.s.ondc_unique_key_id:
            headers["Authorization"] = self.auth_header(body, self.s.ondc_signing_key, self.s.ondc_unique_key_id)
        r = await self.client.post(url, content=body, headers=headers)
        r.raise_for_status()

    # ------------------------------------------------------------ flows
    async def search_and_collect(self, pickup: Location, drop: Location, wait_s: float = 3.0) -> list[CatalogItem]:
        if not self.s.ondc_gateway_url:
            return []
        txn = str(uuid.uuid4())
        _EVENTS[txn] = asyncio.Event()
        try:
            await self._post(
                f"{self.s.ondc_gateway_url.rstrip('/')}/search",
                {"context": self.context("search", txn), "message": self.search_message(pickup, drop)},
            )
            try:
                await asyncio.wait_for(_EVENTS[txn].wait(), timeout=wait_s)
                await asyncio.sleep(0.3)  # let a few more BPPs answer
            except asyncio.TimeoutError:
                pass
            items: list[CatalogItem] = []
            for cb in _INBOX.pop(txn, []):
                if cb["action"] == "on_search":
                    items.extend(parse_on_search(cb))
            return items
        finally:
            _EVENTS.pop(txn, None)

    async def select(self, bpp: dict, txn: str, provider_id: str, item_id: str) -> None:
        await self._post(f"{bpp['bpp_uri'].rstrip('/')}/select", {
            "context": self.context("select", txn, bpp),
            "message": {"order": {"provider": {"id": provider_id}, "items": [{"id": item_id}]}},
        })

    async def confirm(self, bpp: dict, txn: str, order: dict) -> None:
        await self._post(f"{bpp['bpp_uri'].rstrip('/')}/confirm", {
            "context": self.context("confirm", txn, bpp), "message": {"order": order},
        })
