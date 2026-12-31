# OptiPort

Transport optimization agent for Indian cities. Give it a source and a
destination; it compares Uber, Ola, Namma Yatri, Rapido and Quick Ride
(bike, auto, mini, sedan, SUV, carpool) and tells you which is cheapest,
fastest and best value. Later stages hand off to the provider app and then
book for you.

Full specification: [docs/SPEC.md](docs/SPEC.md).

| Stage | What | Status |
|---|---|---|
| 1 | Compare & recommend (API, CLI, web UI, AI agent) | working, estimates from rate cards; live Uber quotes with a server token |
| 2 | Deep-link hand-off, fare feedback → calibration | working (deep links other than Uber need on-device verification) |
| 3 | In-app booking (ONDC/Beckn for Namma Yatri, Uber Rides API) | ONDC select → init → confirm, status updates and cancel built and tested against a fake BPP; needs ONDC staging registration and callback signature checks. Uber not wired |
| 4 | Multimodal (metro + last mile) | planned |

## Quick start

```bash
uv venv && uv pip install -e ".[dev]"
.venv/bin/optiport compare "Koramangala" "Kempegowda Airport" --optimize cheapest
.venv/bin/optiport compare "12.9719,77.6412" "12.9698,77.7500" --at 2026-12-31T18:30 --offline
.venv/bin/optiport serve          # web UI at http://127.0.0.1:8000, API docs at /docs
```

AI agent (`optiport ask`, `POST /v1/agent`, "Ask" box in the web UI) uses Claude by default and needs Claude credentials:

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
.venv/bin/optiport ask "cheapest way from Indiranagar to the airport at 5am tomorrow, 2 bags"
```

Other LLMs work through any OpenAI-compatible chat API with tool calling
(install with `uv pip install -e ".[openai]"`). Set the provider and a model id:

| `OPTIPORT_AGENT_PROVIDER` | Endpoint | API key read from |
|---|---|---|
| `anthropic` (default) | Claude Messages API | `ant auth login` or `ANTHROPIC_API_KEY` |
| `openai` | api.openai.com | `OPENAI_API_KEY` |
| `gemini` | Gemini's OpenAI-compatible endpoint | `GEMINI_API_KEY` |
| `groq` | api.groq.com | `GROQ_API_KEY` |
| `openrouter` | openrouter.ai | `OPENROUTER_API_KEY` |
| `ollama` | localhost:11434 | none |
| `openai_compatible` | `OPTIPORT_AGENT_BASE_URL` | `OPTIPORT_AGENT_API_KEY` |

`OPTIPORT_AGENT_API_KEY` overrides the key for any provider. For a one-off run:
`optiport ask "..." --llm ollama --model <model>`.

## Configuration

All settings are environment variables with the `OPTIPORT_` prefix (a local
dotenv file is also read). Everything is optional — with no keys OptiPort uses
OpenStreetMap Nominatim + OSRM and rate-card estimates.

| Variable | Default | Purpose |
|---|---|---|
| `OPTIPORT_GEOCODER` | `nominatim` | `nominatim`, `google` or `offline` |
| `OPTIPORT_ROUTER` | `osrm` | `osrm`, `google` (traffic-aware) or `offline` |
| `OPTIPORT_GOOGLE_MAPS_API_KEY` | – | for Google geocoding/routing |
| `OPTIPORT_UBER_SERVER_TOKEN` | – | live Uber price estimates (partner access) |
| `OPTIPORT_AGENT_PROVIDER` | `anthropic` | LLM for the NL agent (see above) |
| `OPTIPORT_AGENT_MODEL` | `claude-opus-5-6` for Claude | model id; required for non-Claude providers |
| `OPTIPORT_AGENT_EFFORT` | `low` | Claude effort level |
| `OPTIPORT_AGENT_BASE_URL`, `OPTIPORT_AGENT_API_KEY` | – | custom endpoint / key for the agent |
| `OPTIPORT_DB_PATH` | `optiport.db` | SQLite for feedback + bookings |
| `OPTIPORT_BOOKING_ENABLED` | `false` | Stage 3 in-app booking |
| `OPTIPORT_ONDC_GATEWAY_URL`, `_SUBSCRIBER_ID`, `_SUBSCRIBER_URL`, `_SIGNING_KEY`, `_UNIQUE_KEY_ID` | – | ONDC BAP registration |
| `OPTIPORT_ONDC_CALLBACK_TIMEOUT_S` | `10` | Wait for each ONDC on_* callback |

## API

| Method | Path | |
|---|---|---|
| POST | `/v1/compare` | `{"pickup": "Koramangala", "drop": "Kempegowda Airport", "optimize": "cheapest"}` |
| POST | `/v1/agent` | `{"message": "fastest way to MG Road"}` |
| GET | `/v1/providers` | providers, products, live/booking capabilities |
| POST | `/v1/feedback` | actual fare paid → per-provider calibration |
| POST | `/v1/bookings` | `{"option_id", "confirm": true, "idempotency_key", "rider_name", "rider_phone"}` (phone needed for ONDC) |
| GET | `/v1/bookings/{id}` · POST `/v1/bookings/{id}/cancel` | status + audit trail · cancel |
| POST | `/ondc/on_*` | ONDC/Beckn callbacks |

## How fares are estimated

Rate cards live in [`optiport/data/ratecards/`](optiport/data/ratecards/)
(YAML; `default.yaml` plus per-city overrides). They are **approximate** and
need regular review. The engine applies base fare, per-km and per-minute
charges, minimum fare, booking/pickup fees, airport fee, night charges
(22:00–05:00) and a time-of-day demand curve, then a calibration factor learnt
from rider feedback. Every estimate is labelled as such.

OptiPort does not scrape provider apps or call private APIs: live data comes
only from documented/partner APIs or the ONDC open network.

## Tests

```bash
.venv/bin/pytest
```
