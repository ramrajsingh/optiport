# OptiPort — Transport Optimization Agent

**Status:** Draft v0.1 · **Date:** 2026-12-31 · **Repo:** github.com/ramrajsingh/optiport

## 1. Problem

In Indian cities a single trip can be taken on half a dozen apps — Uber, Ola,
Namma Yatri, Rapido, and sharing/pooling options (Uber Shared/Ola Share where
live, Rapido bike-taxi, Quick Ride carpool). Prices and pickup times differ a
lot between apps, vehicle classes (bike, auto, mini, sedan, SUV) and times of
day. Today the rider opens 3–4 apps and compares by hand.

OptiPort takes a **source**, a **destination** and the rider's **preference**
(cheapest / fastest / balanced) and tells them which option is best — and, in
later stages, books it.

## 2. Goals and non-goals

### Goals
1. One request → a ranked list of ride options across providers and vehicle classes.
2. Each option shows: fare range (₹), pickup ETA, trip duration, total time,
   whether the number is **live** (from the provider) or **estimated**, and a
   confidence score.
3. Clear recommendation: badges for *Cheapest*, *Fastest* and *Best value*.
4. One tap hands off to the provider app with pickup and drop pre-filled (Stage 2).
5. Book on the rider's behalf through official/partner channels, always with an
   explicit rider confirmation (Stage 3).
6. A natural-language front door ("cheapest way to the airport at 5am from
   Indiranagar, 2 bags") driven by an LLM agent.

### Non-goals
- Scraping provider apps or reverse-engineering private APIs. This breaks the
  providers' terms of service, is brittle, and risks the rider's account. Live
  data comes only from documented/partner APIs or open networks (ONDC/Beckn).
- Holding rider money or storing card details. Payment stays inside the
  provider's own flow.
- Driver-side features.

## 3. Users and key scenarios

| # | Scenario | Stage |
|---|----------|-------|
| S1 | "Koramangala → Airport now, cheapest" → ranked table, Namma Yatri cab vs Uber Go vs Ola Mini | 1 |
| S2 | Short hop (3 km) at peak hour → auto/bike ranked above cabs on total time | 1 |
| S3 | Night trip (after 22:00) → night charges applied to autos | 1 |
| S4 | NL query through chat/CLI/API → agent geocodes, compares, explains | 1 |
| S5 | Rider taps "Open in Uber" → Uber app opens with route filled | 2 |
| S6 | Rider reports actual fare paid → estimate model recalibrates | 2 |
| S7 | "Watch this route and tell me when it drops below ₹400" | 2 |
| S8 | "Book the cheapest" → quote re-checked → rider confirms → booked on Namma Yatri via ONDC, status tracked | 3 |
| S9 | Multimodal: metro + last-mile auto beats a cab at peak | 4 |

## 4. Staged roadmap

### Stage 1 — Compare & recommend (this release)
- Geocoding: free-text place → lat/lng (OSM Nominatim by default, Google Maps if key set); raw `lat,lng` accepted.
- Routing: road distance + duration (OSRM by default, Google Routes with traffic if key set; haversine × detour-factor fallback with time-of-day speed model when offline).
- Fare engine: per-city, per-provider, per-product **rate cards** (YAML, editable without code) with base fare, included km, per-km, per-minute, minimum fare, booking/platform fee, night multiplier, pickup charge, and a time-of-day **surge model**.
- Pickup-ETA model by vehicle class and time of day.
- Provider adapters: Uber, Ola, Namma Yatri, Rapido, Quick Ride (carpool). Each adapter returns estimates; adapters with live API credentials (§7) override estimates with live quotes.
- Ranking engine: cheapest / fastest / balanced, with badges and a Pareto-front flag.
- Interfaces: REST API (FastAPI), CLI (`optiport compare …`), minimal web UI, NL agent (`optiport ask …`, `POST /v1/agent`).

### Stage 2 — Hand-off booking & learning
- Deep links / universal links per provider so "Book" opens the provider app pre-filled (templates in config, verified per provider).
- Feedback endpoint: rider submits actual fare + wait time → stored → per-provider/per-city correction factors applied to future estimates.
- Price watch: re-quote a route on a schedule, notify when a threshold is crossed.
- Saved places (home/work) and rider preferences (never bike, max 1 change, AC only).

### Stage 3 — In-app booking
- **ONDC / Beckn mobility** BAP integration — the open, documented route to live quotes and booking for Namma Yatri and other ONDC mobility sellers: `search → on_search → select → on_select → init → on_init → confirm → on_confirm → status/track/cancel`.
- **Uber Rides API** (partner access, rider OAuth with `request` scope): estimates, ride request, status, cancel.
- **Ola / Rapido partner APIs** when partnership access exists; otherwise these stay on deep-link hand-off.
- Booking state machine: `QUOTED → CONFIRM_PENDING → REQUESTED → DRIVER_ASSIGNED → ARRIVING → IN_TRIP → COMPLETED | CANCELLED | FAILED`.
- Safety rails: re-quote immediately before booking; if price moved > X% ask again; explicit rider confirmation for every booking; idempotency keys; cancellation within provider's free window; full audit log.

#### ONDC booking flow (implemented, `optiport/booking/ondc.py` + `OndcBackend`)
1. Live quotes come from `search → on_search`; each live option carries a `booking_ref` (`bpp_id`, `bpp_uri`, `provider_id`, `item_id`, `fulfillment_id`, `transaction_id`). Estimate-only options have none and are handed off to the app.
2. On a confirmed booking: `select` → `on_select` gives a firm quote. If it is above the shown fare by more than `reprice_tolerance`, the booking stops (`price_changed`) before any rider data is sent.
3. `init` sends the rider's name and phone (required; no phone → hand-off) and payment terms (`collected_by: BPP`, `ON-FULFILLMENT`, i.e. pay the driver).
4. `confirm` echoes the `on_init` order; `on_confirm`'s `order.id` becomes the booking's `provider_ref`.
5. Each request waits for the callback with the same `message_id` (`OPTIPORT_ONDC_CALLBACK_TIMEOUT_S`, default 10 s). NACKs, `error` payloads, timeouts and callbacks from a different BPP fail the booking.
6. Unsolicited `on_status` / `on_update` / `on_cancel` pushes move the booking forward by TRV10 fulfillment state (`RIDE_ASSIGNED`, `RIDE_ENROUTE_PICKUP`, `RIDE_ARRIVED_PICKUP`, `RIDE_STARTED`, `RIDE_ENDED`, `RIDE_CANCELLED`). Backward or unknown updates are ignored and audited.
7. Rider cancel sends `cancel` with the order id and waits for `on_cancel`.

Before going live: register the BAP on the ONDC staging registry, host `/ondc/on_*` on a public HTTPS URL, verify callback signatures against the registry (not done yet), and confirm the state and cancellation-reason codes with Namma Yatri on staging.

### Stage 4 — Multimodal & personalization (future)
- Public transit (Namma Metro / BMTC via GTFS) + last-mile ride combinations.
- Learned preferences, calendar-aware suggestions ("leave by 7:40 for your 8:30 flight").

## 5. Architecture

```
            ┌───────────── Interfaces ─────────────┐
            │ CLI   REST API   Web UI   NL Agent   │
            └───────────────┬──────────────────────┘
                            │ TripRequest
                    ┌───────▼────────┐
                    │  Orchestrator  │  compare(trip) / book(option)
                    └──┬──────┬───┬──┘
        geocode/route  │      │   │  rank
          ┌────────────▼┐  ┌──▼───▼─────────┐   ┌──────────┐
          │ geo: Geocoder│  │ Provider       │   │ Ranker   │
          │      Router  │  │ adapters (N)   │──▶│ badges   │
          └──────────────┘  │  ├ estimate ◀──┼── Fare engine (rate cards,
                            │  └ live API    │    surge, ETA, calibration)
                            └────────────────┘
                   Stage 3: booking service + state store + audit log
```

### Module layout

```
optiport/
  models.py          # pydantic domain models
  config.py          # settings from env / .env
  geo/               # geocoders, routers, city detection
  pricing/           # rate cards, fare engine, surge & ETA models, calibration
  providers/         # base adapter + uber, ola, nammayatri, rapido, quickride
  ranking.py         # scoring, badges, pareto
  orchestrator.py    # compare(), quote fan-out with timeouts
  booking/           # Stage 2 deeplinks, Stage 3 booking service + state machine
  agent/             # NL agent: shared tools + Claude and OpenAI-compatible backends
  api/               # FastAPI app + static web UI
  cli.py             # Typer CLI
  data/ratecards/    # YAML rate cards per city
tests/
docs/SPEC.md
```

## 6. Domain model

**Location** `{query?, lat, lng, label?}`

**TripRequest**
| field | type | notes |
|---|---|---|
| pickup, drop | Location \| str | strings are geocoded |
| depart_at | datetime? | default now (Asia/Kolkata) |
| optimize | `cheapest \| fastest \| balanced` | default balanced |
| passengers | int | 1–6; filters bike (1) and auto (≤3) |
| luggage | bool | excludes bike |
| vehicle_classes | list? | allow-list |
| providers | list? | allow-list |
| city | str? | auto-detected from pickup |

**RideOption**
| field | notes |
|---|---|
| provider, product | e.g. `uber`, `Uber Go` |
| vehicle_class | `bike, auto, mini, sedan, suv, shared, carpool` |
| fare_low / fare_high / fare_estimate | ₹, integers |
| pickup_eta_min, trip_duration_min, total_time_min | minutes |
| distance_km | |
| surge_multiplier | ≥ 1.0 |
| source | `live` \| `estimate` |
| confidence | 0–1 (live ≈ 0.95; estimate 0.5–0.75) |
| deeplink | Stage 2 |
| notes | e.g. "night charges apply", "zero-commission; tip optional" |

**CompareResult** `{trip, route{distance_km, duration_min, source}, options[], recommended, badges{cheapest, fastest, best_value}, warnings[]}`

## 7. Data sources & provider strategy

| Provider | Stage 1 data | Live quote route | Booking route |
|---|---|---|---|
| Uber | rate-card estimate | Uber Rides API `/v1.2/estimates/price` + `/time` (needs approved server token) | Uber Rides API ride request (partner + rider OAuth) — Stage 3; else deep link |
| Ola | rate-card estimate | Ola partner API (restricted) | deep link; partner API if granted |
| Namma Yatri | rate-card estimate (zero commission, meter + pickup charge) | **ONDC/Beckn** `search`/`on_search` | **ONDC/Beckn** `select/init/confirm` — primary Stage 3 target |
| Rapido | rate-card estimate (bike/auto/cab) | none public | deep link |
| Quick Ride | per-km carpool estimate | none public | deep link |

Rate cards are approximate and **must be reviewed per city** before relying on
them; every estimate is labelled as such in all interfaces. Calibration from
rider feedback (Stage 2) narrows the error over time.

## 8. Fare & time models

```
chargeable_km  = max(0, distance_km − base_km)
fare_raw       = base_fare + per_km·chargeable_km + per_min·duration_min
               + pickup_charge + booking_fee
fare_raw       = max(fare_raw, min_fare)
fare           = fare_raw · surge(hour, weekday, class) · night(hour)
                 · calibration(provider, city)
fare_low/high  = fare · (1 ∓ spread)    # spread per product, wider for estimates
total_time     = pickup_eta + trip_duration · class_speed_factor
```
- **Surge model**: configurable hourly curve (weekday peaks 08–11, 17–21), scaled by class elasticity (cabs surge more than autos; government-meter autos on Namma Yatri don't surge).
- **Speed model** (offline fallback): city average speed by hour; bikes ×1.25 effective speed at peak, autos ×1.05.
- **Pickup ETA**: base ETA per class (bike 3, auto 4, mini 5, sedan 6, SUV 8, carpool 12 min) × peak factor.

## 9. Ranking

Normalize fare and total time across candidate options to [0,1]; score
`= w_cost·cost_n + w_time·time_n + w_conf·(1−confidence)`.

| mode | w_cost | w_time | w_conf |
|---|---|---|---|
| cheapest | 1.0 | 0 | 0 |
| fastest | 0 | 1.0 | 0 |
| balanced | 0.45 | 0.45 | 0.10 |

Lowest score wins; in the strict modes ties are broken by the other metric
(cheapest → shorter time, fastest → lower fare). Badges: cheapest (min fare), fastest (min total time),
best value (min balanced score). Options not dominated on (fare, time) are
flagged `pareto=True`.

## 10. Interfaces

### REST
| Method | Path | Stage | Purpose |
|---|---|---|---|
| GET | `/health` | 1 | liveness |
| GET | `/v1/providers` | 1 | providers, products, live/estimate status |
| POST | `/v1/compare` | 1 | TripRequest → CompareResult |
| POST | `/v1/agent` | 1 | `{message, history?}` → agent reply + structured result |
| POST | `/v1/feedback` | 2 | actual fare/wait for an option |
| POST | `/v1/bookings` | 3 | book an option (requires `confirm=true`, idempotency key) |
| GET | `/v1/bookings/{id}` | 3 | status |
| POST | `/v1/bookings/{id}/cancel` | 3 | cancel |
| GET | `/` | 1 | web UI |

### CLI
```
optiport compare "Koramangala, Bengaluru" "Kempegowda Airport" --optimize cheapest
optiport ask "fastest way from MG Road to Whitefield at 6pm"
optiport serve --port 8000
```

### NL agent
Pluggable LLM backend (`OPTIPORT_AGENT_PROVIDER`):
- `anthropic` (default): Claude via the Messages API tool runner, default `claude-opus-5-6` at low effort, server-side refusal fallbacks on.
- `openai`, `gemini`, `groq`, `openrouter`, `ollama`, `openai_compatible`: any OpenAI-compatible chat-completions endpoint with tool calling, driven by a manual tool loop (max 6 rounds). Model id must be set explicitly.

Tools are defined once (`optiport/agent/core.py`) and wrapped per backend:
- `compare_rides(pickup, drop, optimize, depart_at?, passengers?, luggage?)`
- `list_providers()`
- Stage 3: `book_ride(option_id)` — gated: returns a confirmation request; booking only happens after the rider confirms through the API/UI, never on the model's say-so.

## 11. Non-functional requirements
- p95 compare latency < 3 s (provider fan-out in parallel, 2.5 s per-adapter timeout; a failing adapter becomes a warning, not an error).
- Works offline (no keys) using fallback routing + rate cards.
- Secrets only via env/.env; never logged.
- Privacy: no location history stored in Stage 1; Stage 2 feedback stored without rider identity unless they sign in.
- Geocoder politeness: Nominatim ≤ 1 req/s, generic User-Agent, results cached.
- Test coverage of fare engine, ranking, orchestrator, API.

## 12. Risks & open questions
1. **Provider API access** — Uber/Ola APIs need partner approval; without it those providers stay estimate + deep link. ONDC is the most open path.
2. **Rate-card drift** — fares change; calibration + periodic review needed. Owner TBD.
3. **Deep-link formats** — need on-device verification per provider (templates are config).
4. **Legal** — booking on a rider's behalf needs provider terms review and rider consent flows.
5. **Bike-taxi legality** varies by state (e.g. Karnataka restrictions) — city-level product enable flags in rate cards.

## 13. Milestones
| Milestone | Contents |
|---|---|
| M1 (Stage 1) | geo, fare engine, 5 adapters (estimate), ranking, API, CLI, web UI, agent, tests |
| M2 (Stage 2) | deep links verified, feedback + calibration store (SQLite), price watch |
| M3 (Stage 3) | ONDC BAP (sandbox → prod), Uber Rides API, booking state machine, audit log |
| M4 (Stage 4) | GTFS transit, multimodal planner |
