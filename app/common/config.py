from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read from environment variables. Locally, `.env` fills in what is missing."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    db_pool_size: int = 5

    # Only the worker and the admin commands need these two.
    webhook_encryption_key: SecretStr | None = None
    allow_local_webhooks: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
