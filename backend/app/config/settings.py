"""Environment-based configuration for CodeDNA application backend."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
load_dotenv(REPO_ROOT / ".env")


def _parse_bool(val: str | None, default: bool) -> bool:
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _parse_origins(val: str | None) -> list[str]:
    if not val:
        return ["http://localhost:5173", "http://127.0.0.1:5173"]
    return [item.strip() for item in val.split(",") if item.strip()]


@dataclass
class Settings:
    ai_service_url: str = field(default_factory=lambda: os.getenv("AI_SERVICE_URL", "http://localhost:8001"))
    validation_engine_url: str = field(default_factory=lambda: os.getenv("VALIDATION_ENGINE_URL", "http://localhost:8002"))
    use_mock_ai: bool = field(default_factory=lambda: _parse_bool(os.getenv("USE_MOCK_AI"), True))
    use_mock_validation: bool = field(default_factory=lambda: _parse_bool(os.getenv("USE_MOCK_VALIDATION"), True))
    database_url: str | None = field(default_factory=lambda: os.getenv("DATABASE_URL"))
    service_timeout_seconds: float = field(default_factory=lambda: float(os.getenv("SERVICE_TIMEOUT_SECONDS", "15")))
    max_source_bytes: int = field(default_factory=lambda: int(os.getenv("MAX_SOURCE_BYTES", "65536")))
    cors_origins: list[str] = field(default_factory=lambda: _parse_origins(os.getenv("CORS_ORIGINS")))
    session_ttl_hours: int = field(default_factory=lambda: int(os.getenv("SESSION_TTL_HOURS", "72")))
    anon_session_ttl_hours: int = field(default_factory=lambda: int(os.getenv("ANON_SESSION_TTL_HOURS", "24")))
    cookie_secure: bool = field(default_factory=lambda: _parse_bool(os.getenv("COOKIE_SECURE"), False))
    allow_anonymous_demo: bool = field(default_factory=lambda: _parse_bool(os.getenv("ALLOW_ANONYMOUS_DEMO"), True))
    rate_limit_enabled: bool = field(default_factory=lambda: _parse_bool(os.getenv("RATE_LIMIT_ENABLED"), True))
    max_daily_validations: int = field(default_factory=lambda: int(os.getenv("MAX_DAILY_VALIDATIONS", "200")))
    max_user_daily_validations: int = field(default_factory=lambda: int(os.getenv("MAX_USER_DAILY_VALIDATIONS", "40")))
    max_anon_ip_daily_validations: int = field(default_factory=lambda: int(os.getenv("MAX_ANON_IP_DAILY_VALIDATIONS", "15")))


settings = Settings()
