"""Configuration management for CodeDNA AI Intelligence Service."""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AllowedProvider = Literal["openai", "groq", "gemini_compat", "ollama"]

PROVIDER_DEFAULT_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "gemini_compat": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "ollama": "http://127.0.0.1:11434/v1/chat/completions",
}

ALLOWED_PROVIDER_HOSTS: frozenset[str] = frozenset(
    {
        "api.openai.com",
        "api.groq.com",
        "generativelanguage.googleapis.com",
        "127.0.0.1",
        "localhost",
    }
)


class Settings(BaseSettings):
    """Environment-backed service settings with safe defaults and secret protection."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    service_name: str = "codedna-ai-service"
    service_version: str = "1.0.0"
    schema_version: str = "1.0"
    strategy_registry_version: str = "1.0"

    ai_service_host: str = Field(default="127.0.0.1", alias="AI_SERVICE_HOST")
    ai_service_port: int = Field(default=8001, ge=1, le=65535, alias="AI_SERVICE_PORT")

    ai_enabled: bool = Field(default=True, alias="AI_ENABLED")
    use_mock_ai: bool = Field(default=False, alias="USE_MOCK_AI")

    ai_provider: AllowedProvider = Field(default="openai", alias="AI_PROVIDER")
    ai_model: str = Field(default="gpt-4o-mini", alias="AI_MODEL")
    ai_api_key: SecretStr | None = Field(default=None, alias="AI_API_KEY")
    ai_base_url: str | None = Field(default=None, alias="AI_BASE_URL")

    ai_timeout_seconds: float = Field(default=20.0, gt=0.5, le=120.0, alias="AI_TIMEOUT_SECONDS")
    ai_max_retries: int = Field(default=2, ge=0, le=5, alias="AI_MAX_RETRIES")
    ai_max_input_tokens: int = Field(default=3000, ge=256, le=16000, alias="AI_MAX_INPUT_TOKENS")
    ai_max_output_tokens: int = Field(default=1500, ge=128, le=8192, alias="AI_MAX_OUTPUT_TOKENS")
    ai_max_concurrency: int = Field(default=8, ge=1, le=64, alias="AI_MAX_CONCURRENCY")
    ai_cache_max_entries: int = Field(default=256, ge=0, le=4096, alias="AI_CACHE_MAX_ENTRIES")
    ai_daily_request_limit: int = Field(default=200, ge=1, le=100000, alias="AI_DAILY_REQUEST_LIMIT")
    ai_per_user_daily_limit: int = Field(default=30, ge=1, le=10000, alias="AI_PER_USER_DAILY_LIMIT")
    ai_monthly_budget_usd: float = Field(default=0.25, ge=0.0, le=100.0, alias="AI_MONTHLY_BUDGET_USD")
    ai_budget_backend: Literal["file", "postgres"] = Field(default="file", alias="AI_BUDGET_BACKEND")
    ai_budget_database_url: str | None = Field(default=None, alias="AI_BUDGET_DATABASE_URL")

    ai_max_source_bytes: int = Field(default=65536, ge=256, le=262144, alias="AI_MAX_SOURCE_BYTES")
    ai_max_statement_bytes: int = Field(
        default=32768, ge=256, le=131072, alias="AI_MAX_STATEMENT_BYTES"
    )
    ai_log_level: str = Field(default="INFO", alias="AI_LOG_LEVEL")

    @field_validator("ai_base_url")
    @classmethod
    def validate_base_url(cls, value: str | None) -> str | None:
        if value is None or value.strip() == "":
            return None
        parsed = urlparse(value.strip())
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("AI_BASE_URL must use http or https scheme.")
        host = (parsed.hostname or "").lower()
        if host not in ALLOWED_PROVIDER_HOSTS:
            raise ValueError(
                f"AI_BASE_URL host '{host}' is not in the allowlisted provider hosts."
            )
        if parsed.scheme == "http" and host not in {"127.0.0.1", "localhost"}:
            raise ValueError("Non-localhost AI_BASE_URL must use https.")
        return value.strip()

    @model_validator(mode="after")
    def validate_provider_url_pair(self) -> "Settings":
        if self.ai_base_url:
            parsed = urlparse(self.ai_base_url)
            host = (parsed.hostname or "").lower()
            if parsed.scheme == "http" and host in {"127.0.0.1", "localhost"} and self.ai_provider != "ollama":
                raise ValueError("Plaintext localhost AI_BASE_URL is only permitted when AI_PROVIDER=ollama.")
        return self

    def resolved_api_key(self) -> str | None:
        """Return API key from AI_API_KEY or provider-specific environment aliases."""
        if self.ai_api_key is not None:
            val = self.ai_api_key.get_secret_value().strip()
            if val:
                return val
        alias_map = {
            "openai": ("OPENAI_API_KEY",),
            "groq": ("GROQ_API_KEY",),
            "gemini_compat": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
            "ollama": (),
        }
        for env_name in alias_map.get(self.ai_provider, ()):
            candidate = os.environ.get(env_name, "").strip()
            if candidate:
                return candidate
        return None

    def resolved_endpoint_url(self) -> str:
        """Return the validated chat completions endpoint for the selected provider."""
        if self.ai_base_url:
            return self.ai_base_url
        return PROVIDER_DEFAULT_URLS[self.ai_provider]

    def has_credentials(self) -> bool:
        """Return whether credentials exist for the configured provider."""
        if self.ai_provider == "ollama":
            return True
        return self.resolved_api_key() is not None

    def effective_mode(self) -> Literal["mock", "fallback", "live_configured", "live_unconfigured"]:
        """Return explicit operational mode without leaking secrets."""
        if self.use_mock_ai:
            return "mock"
        if not self.ai_enabled:
            return "fallback"
        if self.has_credentials():
            return "live_configured"
        return "live_unconfigured"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached service settings."""
    return Settings()
