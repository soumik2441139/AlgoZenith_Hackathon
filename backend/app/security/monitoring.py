"""Optional Sentry error monitoring with strict sensitive-data scrubbing.

Disabled by default whenever `SENTRY_DSN` is empty. Never transmits user source code,
passwords, cookies, auth headers, worker tokens, database URLs, or private counterexamples.
"""

from __future__ import annotations

from typing import Any

SENSITIVE_KEYS = frozenset(
    {
        "source_code",
        "candidate_solution",
        "reference_solution",
        "counterexample_input",
        "input_data",
        "password",
        "password_hash",
        "authorization",
        "cookie",
        "set-cookie",
        "x-worker-token",
        "x-reconciler-token",
        "upstash-signature",
        "database_url",
        "direct_database_url",
        "api_key",
        "openai_api_key",
        "groq_api_key",
        "modal_token_secret",
        "qstash_token",
    }
)


def _scrub_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).strip().lower() in SENSITIVE_KEYS:
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = _scrub_obj(v)
        return cleaned
    if isinstance(obj, list):
        return [_scrub_obj(item) for item in obj]
    return obj


def scrub_sentry_event(event: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Sentry `before_send` hook that strips private user code, credentials, and execution data."""
    scrubbed = _scrub_obj(event)
    req = scrubbed.get("request")
    if isinstance(req, dict):
        if "cookies" in req:
            req["cookies"] = "[REDACTED]"
        if "data" in req and isinstance(req["data"], str) and len(req["data"]) > 256:
            req["data"] = "[REDACTED_BODY]"
    return scrubbed


def init_sentry_if_configured(*, dsn: str, environment: str = "development", release: str | None = None) -> bool:
    """Initialize Sentry SDK ONLY when a non-empty DSN is explicitly provided."""
    cleaned_dsn = (dsn or "").strip()
    if not cleaned_dsn:
        return False
    try:
        import sentry_sdk
    except ImportError:
        return False

    sentry_sdk.init(
        dsn=cleaned_dsn,
        environment=environment,
        release=release,
        send_default_pii=False,
        traces_sample_rate=0.05,
        before_send=scrub_sentry_event,
    )
    return True
