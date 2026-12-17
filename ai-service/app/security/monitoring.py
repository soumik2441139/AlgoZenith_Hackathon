"""Optional privacy-scrubbed Sentry instrumentation for CodeDNA AI Intelligence Service."""

from __future__ import annotations

import logging
import os
from typing import Any

_LOG = logging.getLogger("codedna.ai.monitoring")

_SENSITIVE_KEYS = frozenset(
    {
        "source",
        "source_code",
        "candidate_source_excerpt",
        "stdin",
        "stdout",
        "stderr",
        "expected_output",
        "actual_output",
        "api_key",
        "ai_api_key",
        "openai_api_key",
        "groq_api_key",
        "authorization",
        "cookie",
        "database_url",
        "ai_budget_database_url",
        "password",
        "token",
    }
)


def _scrub(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if str(k).strip().lower() in _SENSITIVE_KEYS else _scrub(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_scrub(i) for i in obj]
    return obj


def scrub_ai_sentry_event(event: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    cleaned = _scrub(event)
    req = cleaned.get("request")
    if isinstance(req, dict):
        req["data"] = "[REDACTED_BODY]"
        if "cookies" in req:
            req["cookies"] = "[REDACTED]"
    return cleaned


def init_ai_sentry_if_configured() -> bool:
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk

        rate = max(0.0, min(1.0, float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.05"))))
        sentry_sdk.init(
            dsn=dsn,
            environment=os.getenv("SENTRY_ENVIRONMENT", "development").strip(),
            release=os.getenv("SENTRY_RELEASE", "").strip() or None,
            send_default_pii=False,
            traces_sample_rate=rate,
            before_send=scrub_ai_sentry_event,
        )
        sentry_sdk.set_tag("service", "codedna-ai-service")
        return True
    except Exception as exc:
        _LOG.warning("AI Sentry init skipped: %s", exc)
        return False
