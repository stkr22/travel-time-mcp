"""Runtime configuration, loaded from ``TRAVEL_TIME_*`` environment variables."""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Server settings."""

    model_config = SettingsConfigDict(env_prefix="TRAVEL_TIME_", extra="ignore")

    mcp_token: SecretStr | None = None
    """Static bearer token required on every MCP request. Unset disables auth (local development only)."""

    host: str = "0.0.0.0"  # noqa: S104 - listens inside a pod; the network policy is the boundary
    port: int = 8000


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""
    return Settings()
