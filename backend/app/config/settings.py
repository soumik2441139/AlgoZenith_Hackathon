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
    # Anonymous demo sessions are OFF by default. They can only be enabled explicitly for isolated
    # local development/CI (ALLOW_ANONYMOUS_DEMO=true) and are force-disabled whenever
    # COOKIE_SECURE=true (production) — see backend.app.auth.security.anonymous_demo_permitted().
    allow_anonymous_demo: bool = field(default_factory=lambda: _parse_bool(os.getenv("ALLOW_ANONYMOUS_DEMO"), False))
    rate_limit_enabled: bool = field(default_factory=lambda: _parse_bool(os.getenv("RATE_LIMIT_ENABLED"), True))
    max_daily_validations: int = field(default_factory=lambda: int(os.getenv("MAX_DAILY_VALIDATIONS", "200")))
    max_user_daily_validations: int = field(default_factory=lambda: int(os.getenv("MAX_USER_DAILY_VALIDATIONS", "40")))
    max_anon_ip_daily_validations: int = field(default_factory=lambda: int(os.getenv("MAX_ANON_IP_DAILY_VALIDATIONS", "15")))
    # Event-driven PAYG worker & async job queue settings
    payg_mode: bool = field(default_factory=lambda: _parse_bool(os.getenv("PAYG_MODE"), False))
    execution_provider: str = field(default_factory=lambda: os.getenv("CODEDNA_EXECUTION_PROVIDER", "docker").strip().lower())
    azure_subscription_id: str = field(default_factory=lambda: os.getenv("AZURE_SUBSCRIPTION_ID", ""))
    azure_resource_group: str = field(default_factory=lambda: os.getenv("AZURE_RESOURCE_GROUP", ""))
    azure_worker_vm_name: str = field(default_factory=lambda: os.getenv("AZURE_WORKER_VM_NAME", ""))
    azure_managed_identity_client_id: str = field(default_factory=lambda: os.getenv("AZURE_MANAGED_IDENTITY_CLIENT_ID", ""))
    worker_shared_secret: str = field(default_factory=lambda: os.getenv("WORKER_SHARED_SECRET", ""))
    worker_reconciler_token: str = field(default_factory=lambda: os.getenv("WORKER_RECONCILER_TOKEN", ""))
    worker_idle_shutdown_seconds: int = field(default_factory=lambda: int(os.getenv("WORKER_IDLE_SHUTDOWN_SECONDS", "300")))
    worker_max_daily_runtime_seconds: int = field(default_factory=lambda: int(os.getenv("WORKER_MAX_DAILY_RUNTIME_SECONDS", "7200")))
    worker_max_monthly_runtime_seconds: int = field(default_factory=lambda: int(os.getenv("WORKER_MAX_MONTHLY_RUNTIME_SECONDS", "198000")))
    worker_max_continuous_runtime_seconds: int = field(default_factory=lambda: int(os.getenv("WORKER_MAX_CONTINUOUS_RUNTIME_SECONDS", "3600")))
    async_queue_max_depth: int = field(default_factory=lambda: int(os.getenv("ASYNC_QUEUE_MAX_DEPTH", "100")))
    async_job_lease_seconds: int = field(default_factory=lambda: int(os.getenv("ASYNC_JOB_LEASE_SECONDS", "180")))
    async_job_max_attempts: int = field(default_factory=lambda: int(os.getenv("ASYNC_JOB_MAX_ATTEMPTS", "2")))
    async_job_reserve_seconds: int = field(default_factory=lambda: int(os.getenv("ASYNC_JOB_RESERVE_SECONDS", "180")))
    # Optional Upstash QStash push dispatch (preserves Azure PAYG mode when disabled)
    qstash_enabled: bool = field(default_factory=lambda: _parse_bool(os.getenv("QSTASH_ENABLED"), False))
    qstash_token: str = field(default_factory=lambda: os.getenv("QSTASH_TOKEN", ""))
    qstash_current_signing_key: str = field(default_factory=lambda: os.getenv("QSTASH_CURRENT_SIGNING_KEY", ""))
    qstash_next_signing_key: str = field(default_factory=lambda: os.getenv("QSTASH_NEXT_SIGNING_KEY", ""))
    qstash_dispatch_url: str = field(default_factory=lambda: os.getenv("QSTASH_DISPATCH_URL", ""))
    qstash_publish_lease_seconds: int = field(default_factory=lambda: int(os.getenv("QSTASH_PUBLISH_LEASE_SECONDS", "30")))
    # Durable VM-independent Modal consumer trigger (fail-closed if unset when execution_provider=modal)
    modal_consumer_trigger_mode: str = field(
        default_factory=lambda: os.getenv("MODAL_CONSUMER_TRIGGER_MODE", "unconfigured").strip().lower()
    )
    azure_modal_consumer_job_name: str = field(default_factory=lambda: os.getenv("AZURE_MODAL_CONSUMER_JOB_NAME", ""))
    modal_consumer_webhook_url: str = field(default_factory=lambda: os.getenv("MODAL_CONSUMER_WEBHOOK_URL", ""))
    modal_consumer_webhook_secret: str = field(default_factory=lambda: os.getenv("MODAL_CONSUMER_WEBHOOK_SECRET", ""))
    # Optional Sentry monitoring (strictly disabled when SENTRY_DSN is empty)
    sentry_dsn: str = field(default_factory=lambda: os.getenv("SENTRY_DSN", ""))
    sentry_environment: str = field(default_factory=lambda: os.getenv("SENTRY_ENVIRONMENT", "development"))
    sentry_release: str = field(default_factory=lambda: os.getenv("SENTRY_RELEASE", ""))
    sentry_traces_sample_rate: float = field(default_factory=lambda: float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.05")))
    # Optional Resend transactional email & account email verification (server-side only)
    resend_api_key: str = field(default_factory=lambda: os.getenv("RESEND_API_KEY", ""))
    resend_from_email: str = field(default_factory=lambda: os.getenv("RESEND_FROM_EMAIL", ""))
    resend_webhook_secret: str = field(default_factory=lambda: os.getenv("RESEND_WEBHOOK_SECRET", ""))
    app_public_url: str = field(default_factory=lambda: os.getenv("APP_PUBLIC_URL", ""))
    email_verification_required: bool = field(default_factory=lambda: _parse_bool(os.getenv("EMAIL_VERIFICATION_REQUIRED"), False))
    email_verification_method: str = field(
        default_factory=lambda: os.getenv("EMAIL_VERIFICATION_METHOD", "otp").strip().lower() or "otp"
    )
    email_verification_token_ttl_seconds: int = field(
        default_factory=lambda: int(os.getenv("EMAIL_VERIFICATION_TOKEN_TTL_SECONDS", "3600"))
    )
    # Email OTP security & abuse controls
    email_otp_hmac_secret: str = field(default_factory=lambda: os.getenv("EMAIL_OTP_HMAC_SECRET", ""))
    email_otp_hmac_key_version: str = field(
        default_factory=lambda: os.getenv("EMAIL_OTP_HMAC_KEY_VERSION", "v1").strip() or "v1"
    )
    email_outbox_encryption_key: str = field(default_factory=lambda: os.getenv("EMAIL_OUTBOX_ENCRYPTION_KEY", ""))
    email_outbox_encryption_key_version: str = field(
        default_factory=lambda: os.getenv("EMAIL_OUTBOX_ENCRYPTION_KEY_VERSION", "v1").strip() or "v1"
    )
    email_otp_ttl_seconds: int = field(default_factory=lambda: int(os.getenv("EMAIL_OTP_TTL_SECONDS", "300")))
    email_otp_max_attempts: int = field(default_factory=lambda: int(os.getenv("EMAIL_OTP_MAX_ATTEMPTS", "5")))
    email_otp_cumulative_max_attempts_window: int = field(
        default_factory=lambda: int(os.getenv("EMAIL_OTP_CUMULATIVE_MAX_ATTEMPTS_WINDOW", "12"))
    )
    email_otp_resend_cooldown_seconds: int = field(
        default_factory=lambda: int(os.getenv("EMAIL_OTP_RESEND_COOLDOWN_SECONDS", "60"))
    )
    email_otp_resend_limit: int = field(default_factory=lambda: int(os.getenv("EMAIL_OTP_RESEND_LIMIT", "3")))
    email_otp_resend_window_seconds: int = field(
        default_factory=lambda: int(os.getenv("EMAIL_OTP_RESEND_WINDOW_SECONDS", "900"))
    )
    email_otp_daily_user_limit: int = field(default_factory=lambda: int(os.getenv("EMAIL_OTP_DAILY_USER_LIMIT", "10")))
    email_global_daily_limit: int = field(default_factory=lambda: int(os.getenv("EMAIL_GLOBAL_DAILY_LIMIT", "90")))
    email_password_reset_reserved_daily: int = field(
        default_factory=lambda: int(os.getenv("EMAIL_PASSWORD_RESET_RESERVED_DAILY", "15"))
    )
    email_global_monthly_limit: int = field(
        default_factory=lambda: int(os.getenv("EMAIL_GLOBAL_MONTHLY_LIMIT", "2500"))
    )
    email_password_reset_reserved_monthly: int = field(
        default_factory=lambda: int(os.getenv("EMAIL_PASSWORD_RESET_RESERVED_MONTHLY", "300"))
    )
    email_dispatch_max_concurrency: int = field(
        default_factory=lambda: int(os.getenv("EMAIL_DISPATCH_MAX_CONCURRENCY", "4"))
    )
    email_retention_days: int = field(
        default_factory=lambda: int(os.getenv("EMAIL_RETENTION_DAYS", "30"))
    )
    password_reset_token_ttl_seconds: int = field(
        default_factory=lambda: int(os.getenv("PASSWORD_RESET_TOKEN_TTL_SECONDS", "600"))
    )


settings = Settings()
