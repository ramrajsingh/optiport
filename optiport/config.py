"""Runtime settings, read from OPTIPORT_* environment variables (or a local dotenv file)."""

from __future__ import annotations

from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

IST = ZoneInfo("Asia/Kolkata")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OPTIPORT_", env_file=".env", extra="ignore")

    geocoder: str = "nominatim"  # nominatim | google | offline
    router: str = "osrm"  # osrm | google | offline
    google_maps_api_key: str | None = None
    nominatim_url: str = "https://nominatim.openstreetmap.org"
    osrm_url: str = "https://router.project-osrm.org"
    user_agent: str = "optiport/0.1 (ride-comparison prototype)"
    http_timeout_s: float = 6.0
    provider_timeout_s: float = 2.5

    uber_server_token: str | None = None

    # NL agent: anthropic (Claude) | openai | gemini | groq | openrouter | ollama | openai_compatible
    agent_provider: str = "anthropic"
    agent_model: str | None = None  # default claude-opus-5-6 for anthropic; required for the others
    agent_effort: str = "low"  # Claude only
    agent_base_url: str | None = None  # override the provider's endpoint
    agent_api_key: SecretStr | None = None  # else the provider's usual variable, e.g. OPENAI_API_KEY

    # Stage 2
    db_path: str = "optiport.db"

    # Stage 3
    booking_enabled: bool = False
    ondc_gateway_url: str | None = None
    ondc_subscriber_id: str | None = None
    ondc_subscriber_url: str | None = None
    ondc_signing_key: str | None = None  # base64 ed25519 private key
    ondc_unique_key_id: str | None = None
    ondc_callback_timeout_s: float = 10.0  # wait for on_select/on_init/on_confirm
    reprice_tolerance: float = 0.10  # re-confirm if price moved more than this


@lru_cache
def get_settings() -> Settings:
    return Settings()
