from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    database_url: SecretStr
    telegram_token: SecretStr = SecretStr("")
    keyring: SecretStr
    admin_ids: set[int] = Field(default_factory=set)
    embedding_model: str = ""
    context_chars: int = Field(default=16000, ge=5000, le=40000)
    message_chars: int = Field(default=4000, ge=500, le=8000)
    openrouter_timeout: float = Field(default=40, ge=5, le=90)


@lru_cache
def settings() -> Settings:
    return Settings()
