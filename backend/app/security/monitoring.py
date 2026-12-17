"""Optional Sentry error & performance monitoring with strict sensitive-data scrubbing.

Disabled by default whenever `SENTRY_DSN` is empty. Never transmits user source code,
passwords, cookies, CSRF tokens, auth headers, API keys, Resend tokens, email verification
tokens, worker tokens, database URLs, or private testcase inputs/outputs.
Sentry failures are strictly isolated and can never break application execution.
"""

from __future__ import annotations

import logging
from typing import Any

_LOG = logging.getLogger(__name__)

SENSITIVE_KEYS = frozenset(
    {
        "source_code",
        "source",
        "candidate_solution",
        "reference_solution",
        "counterexample_input",
        "original_input",
        "reduced_input",
        "input_data",
        "stdin",
        "stdout",
        "stderr",
        "expected_output",
        "actual_output",
        "testcase",
        "password",
        "password_hash",
        "authorization",
        "cookie",
        "set-cookie",
        "csrf_token",
        "x-csrf-token",
        "x-worker-token",
        "x-reconciler-token",
        "upstash-signature",
        "svix-signature",
        "database_url",
        "direct_database_url",
        "api_key",
        "openai_api_key",
        "groq_api_key",
        "ai_api_key",
        "modal_token_id",
        "modal_token_secret",
        "qstash_token",
        "resend_api_key",
        "resend_webhook_secret",
        "sentry_auth_token",
        "verification_token",
        "email_verification_token",
        "token",
        "token_hash",
        "lease_token",
        "otp",
        "otp_code",
        "otp_hash",
        "reset_token",
        "new_password",
        "email_otp_hmac_secret",
        "email_outbox_encryption_key",
        "encrypted_payload",
        "html_body",
        "text_body",
        "daytona_api_key",
    }
)

_SENTRY_INITIALIZED = False


SENSITIVE_SUBSTRINGS = (
    "otp",
    "secret",
    "token",
    "password",
    "passwd",
    "api_key",
    "encryption_key",
    "hmac",
    "html_body",
    "text_body",
    "encrypted_payload",
    "cookie",
    "authorization",
    "cipher",
    "plaintext",
)


def _is_sensitive_key(key: str) -> bool:
    low = str(key).strip().lower()
    if low in SENSITIVE_KEYS:
        return True
    if low in {"html", "text", "key"}:
        return True
    return any(sub in low for sub in SENSITIVE_SUBSTRINGS)


def _scrub_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if _is_sensitive_key(k):
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = _scrub_obj(v)
        return cleaned
    if isinstance(obj, list):
        return [_scrub_obj(item) for item in obj]
    return obj


def _strip_stack_frame_locals(event: dict[str, Any]) -> None:
    """Remove local variable snapshots from all stack frames to prevent secret/OTP leakage."""
    exc_block = event.get("exception")
    if isinstance(exc_block, dict) and isinstance(exc_block.get("values"), list):
        for exc_val in exc_block["values"]:
            if not isinstance(exc_val, dict):
                continue
            st = exc_val.get("stacktrace")
            if isinstance(st, dict) and isinstance(st.get("frames"), list):
                for frame in st["frames"]:
                    if isinstance(frame, dict) and "vars" in frame:
                        frame.pop("vars", None)


def scrub_sentry_event(event: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Sentry `before_send` hook stripping private user code, credentials, tokens, locals, and execution I/O."""
    scrubbed = _scrub_obj(event)
    if isinstance(scrubbed, dict):
        _strip_stack_frame_locals(scrubbed)
    req = scrubbed.get("request")
    if isinstance(req, dict):
        if "cookies" in req:
            req["cookies"] = "[REDACTED]"
        if "headers" in req and isinstance(req["headers"], dict):
            req["headers"] = _scrub_obj(req["headers"])
        if "data" in req:
            req["data"] = "[REDACTED_BODY]"
        if "query_string" in req and isinstance(req["query_string"], str) and "token=" in req["query_string"].lower():
            req["query_string"] = "[REDACTED_QUERY]"
    return scrubbed


def scrub_sentry_breadcrumb(crumb: dict[str, Any], _hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Sentry `before_breadcrumb` hook preventing tokens, passwords, or source from leaking in breadcrumbs."""
    cleaned = _scrub_obj(crumb)
    data = cleaned.get("data")
    if isinstance(data, dict) and isinstance(data.get("url"), str) and "token=" in data["url"].lower():
        data["url"] = data["url"].split("?", 1)[0] + "?[REDACTED]"
    return cleaned


def init_sentry_if_configured(
    *,
    dsn: str,
    environment: str = "development",
    release: str | None = None,
    traces_sample_rate: float = 0.05,
    service_name: str = "codedna-backend",
) -> bool:
    """Initialize Sentry SDK ONLY when a non-empty DSN is explicitly provided (idempotent, fail-safe)."""
    global _SENTRY_INITIALIZED
    cleaned_dsn = (dsn or "").strip()
    if not cleaned_dsn:
        return False
    if _SENTRY_INITIALIZED:
        return True
    try:
        import sentry_sdk
    except ImportError:
        return False

    try:
        bounded_rate = max(0.0, min(1.0, float(traces_sample_rate)))
        sentry_sdk.init(
            dsn=cleaned_dsn,
            environment=(environment or "development").strip(),
            release=(release or "").strip() or None,
            send_default_pii=False,
            include_local_variables=False,
            traces_sample_rate=bounded_rate,
            before_send=scrub_sentry_event,
            before_breadcrumb=scrub_sentry_breadcrumb,
        )
        sentry_sdk.set_tag("service", service_name)
        _SENTRY_INITIALIZED = True
        return True
    except Exception as exc:
        _LOG.warning("Sentry initialization skipped due to SDK error: %s", exc)
        return False


def capture_execution_infra_error(
    exc: BaseException,
    *,
    job_id: str | None = None,
    session_id: str | None = None,
    provider: str | None = None,
    operation: str | None = None,
    attempt: int | None = None,
    release: str | None = None,
    environment: str | None = None,
) -> bool:
    """Report genuine execution/orchestration infrastructure failures with safe non-PII tags only.

    Never call this for ordinary candidate validation results (compile_error, wrong_answer,
    runtime_error, time_limit_exceeded). Never attach source code, stdin, stdout, or outputs.
    """
    try:
        import sentry_sdk

        with sentry_sdk.push_scope() as scope:
            if job_id:
                scope.set_tag("codedna.job_id", str(job_id))
            if session_id:
                scope.set_tag("codedna.session_id", str(session_id))
            if provider:
                scope.set_tag("codedna.execution_provider", str(provider))
            if operation:
                scope.set_tag("codedna.operation", str(operation))
            if attempt is not None:
                scope.set_tag("codedna.attempt", str(int(attempt)))
            if release:
                scope.set_tag("codedna.release", str(release))
            if environment:
                scope.set_tag("codedna.environment", str(environment))
            sentry_sdk.capture_exception(exc)
        return True
    except Exception:
        return False


def get_trace_propagation_headers() -> dict[str, str]:
    """Return active Sentry W3C/baggage trace headers for cross-service propagation (empty if inactive)."""
    try:
        import sentry_sdk

        headers: dict[str, str] = {}
        trace_hdr = sentry_sdk.get_traceparent()
        baggage_hdr = sentry_sdk.get_baggage()
        if trace_hdr:
            headers["sentry-trace"] = trace_hdr
        if baggage_hdr:
            headers["baggage"] = baggage_hdr
        return headers
    except Exception:
        return {}
