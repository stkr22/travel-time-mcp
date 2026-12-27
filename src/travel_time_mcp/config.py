"""Runtime configuration, loaded from ``TRAVEL_TIME_*`` environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Positive = Annotated[float, Field(gt=0)]
Hour = Annotated[int, Field(ge=0, le=23)]


class Settings(BaseSettings):
    """Server settings."""

    model_config = SettingsConfigDict(env_prefix="TRAVEL_TIME_", extra="ignore")

    mcp_token: SecretStr | None = None
    """Static bearer token required on every MCP request. Unset disables auth (local development only)."""

    host: str = "0.0.0.0"  # noqa: S104 - listens inside a pod; the network policy is the boundary
    port: int = 8000

    database_path: Path = Path("travel-time.sqlite3")
    places_file: Path | None = None
    """GeoJSON file behind ``reachable_places``."""

    transitous_url: str = "https://api.transitous.org"
    contact: str = "https://github.com/stkr22/travel-time-mcp"
    """Sent in the User-Agent; the Transitous usage policy requires a way to reach the operator."""
    request_timeout_seconds: Positive = 20
    request_budget: Annotated[int, Field(ge=0)] = 500
    """Requests per rolling 24 hours. Transitous wants to be asked first above roughly 720."""
    failure_cooldown_seconds: Annotated[float, Field(ge=0)] = 60
    """Pause after an outage, so that questions neither wait for the timeout nor burn the budget."""
    street_batch_size: Annotated[int, Field(ge=1)] = 128
    """Destinations per one-to-many request; Transitous rejects more than 128."""

    reuse_radius_m: Annotated[float, Field(ge=0)] = 250
    borderline_minutes: Annotated[int, Field(ge=0)] = 5
    transit_expiry_days: Positive = 21
    street_expiry_days: Positive = 182

    timezone: ZoneInfo = ZoneInfo("Europe/Berlin")
    """Decides the time slot, and applies to departure times without an offset."""
    day_start_hour: Hour = 6
    evening_start_hour: Hour = 18
    night_start_hour: Hour = 23

    transit_max_minutes: Annotated[int, Field(ge=1, le=90)] = 60
    """How far each public transport search reaches; Transitous stops at 90."""
    transit_departures: Annotated[int, Field(ge=1)] = 4
    """Departures combined per search. A single one depends too much on just catching a bus."""
    transit_departure_interval_minutes: Positive = 5
    street_max_minutes: Annotated[int, Field(ge=1, le=360)] = 120

    last_walk_max_m: Annotated[float, Field(ge=0)] = 800
    walk_detour_factor: Annotated[float, Field(ge=1)] = 1.3
    walk_m_per_minute: Positive = 80

    rough_transit_kmh: Positive = 12
    """Straight-line speeds for guesses while routing is unavailable. Walking uses the two values above."""
    rough_bike_kmh: Positive = 12
    rough_car_kmh: Positive = 25

    @model_validator(mode="after")
    def _slots_in_order(self) -> Settings:
        if not self.day_start_hour < self.evening_start_hour < self.night_start_hour:
            raise ValueError("day_start_hour, evening_start_hour and night_start_hour must be in ascending order")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""
    return Settings()
