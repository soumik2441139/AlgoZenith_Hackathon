"""Resend transactional email client, hashed verification tokens, outbox & webhook handler.

Design invariants:
  - Server-side only (`RESEND_API_KEY` never exposed to frontend or sandboxes).
  - Never logs raw verification tokens or API keys.
  - Verification tokens are cryptographically random (`secrets.token_urlsafe(32)`),
    single-use, time-limited, and stored ONLY as SHA-256 hashes.
  - Email delivery is persisted in `email_delivery_outbox` (independent of Modal C++ workers)
    so registration never fails solely due to transient Resend outages.
  - Webhooks require valid Svix HMAC-SHA256 signature verification; unsigned requests are rejected.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import anyio
import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.config.settings import Settings, settings as default_settings
from backend.app.email.crypto import (
    OutboxCryptoConfigError,
    OutboxDecryptionError,
    build_outbox_aad,
    decrypt_outbox_payload,
    encrypt_outbox_payload,
    get_outbox_encryption_key,
)
from backend.app.email.templates import (
    RenderedEmail,
    render_account_verification_email,
    render_verification_confirmed_email,
    render_verification_reminder_email,
)
from database.models import EmailDeliveryOutbox, EmailOTPChallenge, EmailVerificationToken, UserAccount

_LOG = logging.getLogger("codedna.email")
RESEND_SEND_URL = "https://api.resend.com/emails"
QSTASH_PUBLISH_BASE = "https://qstash.upstash.io/v2/publish"
WEBHOOK_TOLERANCE_SECONDS = 300
_EMAIL_DISPATCH_LIMITER: anyio.CapacityLimiter | None = None
_TERMINAL_OUTBOX_STATUSES = frozenset({"delivered", "bounced", "complained", "failed", "expired", "canceled"})
_NON_DISPATCHABLE_STATUSES = frozenset({"sent", "delivery_delayed", "delivered", "bounced", "complained", "expired", "failed", "canceled"})


def _get_dispatch_limiter(max_concurrency: int = 8) -> anyio.CapacityLimiter:
    global _EMAIL_DISPATCH_LIMITER
    cap = max(1, int(max_concurrency))
    if _EMAIL_DISPATCH_LIMITER is None or _EMAIL_DISPATCH_LIMITER.total_tokens != cap:
        _EMAIL_DISPATCH_LIMITER = anyio.CapacityLimiter(cap)
    return _EMAIL_DISPATCH_LIMITER


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def hash_verification_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_verification_token(
    db: Session,
    *,
    user_id: str,
    ttl_seconds: int = 3600,
    invalidate_previous: bool = True,
) -> tuple[EmailVerificationToken, str]:
    """Generate a single-use random verification token, storing ONLY its SHA-256 hash."""
    now = _utcnow()
    if invalidate_previous:
        (
            db.query(EmailVerificationToken)
            .filter(
                EmailVerificationToken.user_id == user_id,
                EmailVerificationToken.used_at.is_(None),
                EmailVerificationToken.invalidated_at.is_(None),
            )
            .update({EmailVerificationToken.invalidated_at: now}, synchronize_session=False)
        )

    raw_token = secrets.token_urlsafe(32)
    token_row = EmailVerificationToken(
        token_id=f"evt_{uuid.uuid4().hex[:12]}",
        user_id=user_id,
        token_hash=hash_verification_token(raw_token),
        expires_at=now + timedelta(seconds=max(60, int(ttl_seconds))),
        created_at=now,
    )
    db.add(token_row)
    db.flush()
    return token_row, raw_token


def verify_email_token(db: Session, *, raw_token: str) -> tuple[UserAccount | None, str]:
    """Validate and consume a single-use email verification token.

    Returns `(user, reason)` where `reason` is one of:
      `"verified"`, `"invalid"`, `"expired"`, `"already_used"`, `"invalidated"`.
    """
    cleaned = (raw_token or "").strip()
    if not cleaned:
        return None, "invalid"
    token_hash = hash_verification_token(cleaned)
    row = db.query(EmailVerificationToken).filter(EmailVerificationToken.token_hash == token_hash).first()
    if row is None:
        return None, "invalid"
    if row.used_at is not None:
        return None, "already_used"
    if row.invalidated_at is not None:
        return None, "invalidated"
    now = _utcnow()
    if _as_utc(row.expires_at) <= now:
        return None, "expired"

    user = db.get(UserAccount, row.user_id)
    if user is None:
        return None, "invalid"

    row.used_at = now
    user.email_verified = True
    user.email_verified_at = now
    # Invalidate any other outstanding link tokens AND OTP challenges for this user.
    (
        db.query(EmailVerificationToken)
        .filter(
            EmailVerificationToken.user_id == user.user_id,
            EmailVerificationToken.token_id != row.token_id,
            EmailVerificationToken.used_at.is_(None),
            EmailVerificationToken.invalidated_at.is_(None),
        )
        .update({EmailVerificationToken.invalidated_at: now}, synchronize_session=False)
    )
    (
        db.query(EmailOTPChallenge)
        .filter(
            EmailOTPChallenge.user_id == user.user_id,
            EmailOTPChallenge.purpose == "signup_verification",
            EmailOTPChallenge.used_at.is_(None),
            EmailOTPChallenge.invalidated_at.is_(None),
        )
        .update(
            {
                EmailOTPChallenge.invalidated_at: now,
                EmailOTPChallenge.invalidation_reason: "verified_via_link",
                EmailOTPChallenge.updated_at: now,
            },
            synchronize_session=False,
        )
    )
    db.flush()
    return user, "verified"


def build_verification_url(raw_token: str, *, cfg: Settings | None = None) -> str:
    c = cfg or default_settings
    base = (c.app_public_url or "http://localhost:5173").strip().rstrip("/")
    return f"{base}/verify-email?token={raw_token}"


def purge_outbox_payload(delivery: EmailDeliveryOutbox, *, now: datetime | None = None) -> None:
    """Erase sensitive email payload content from an outbox row while retaining audit metadata."""
    ts = now or _utcnow()
    delivery.html_body = ""
    delivery.text_body = ""
    delivery.encrypted_payload = None
    delivery.payload_purged_at = ts
    delivery.updated_at = ts


class EmailQuotaExceededError(Exception):
    """Raised when an atomic global daily email quota bucket is exhausted."""

    def __init__(self, bucket: str, limit: int) -> None:
        self.bucket = bucket
        self.limit = limit
        super().__init__(f"Global daily email quota exceeded for '{bucket}' (limit={limit}).")


def _atomic_reserve_quota_in_tx(
    db: Session,
    *,
    bucket: str,
    limit: int,
    now: datetime,
    period_key: str | None = None,
) -> bool:
    """Atomically increment a daily/monthly `usage_quotas` counter inside the active DB transaction.

    Uses PostgreSQL `ON CONFLICT DO NOTHING` / SQLite `INSERT OR IGNORE` followed by a
    conditional `UPDATE ... WHERE count < :lim` so concurrent replicas can never race past
    `limit`, and a rollback of the surrounding transaction automatically releases the unit.
    """
    if limit <= 0:
        return False
    day = period_key or now.strftime("%Y-%m-%d")
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if is_pg:
        db.execute(
            text(
                "INSERT INTO usage_quotas (day_utc, bucket, scope_key, count, updated_at) "
                "VALUES (:day, :bucket, 'global', 0, :now) "
                "ON CONFLICT (day_utc, bucket, scope_key) DO NOTHING"
            ),
            {"day": day, "bucket": bucket, "now": now},
        )
    else:
        db.execute(
            text(
                "INSERT OR IGNORE INTO usage_quotas (day_utc, bucket, scope_key, count, updated_at) "
                "VALUES (:day, :bucket, 'global', 0, :now)"
            ),
            {"day": day, "bucket": bucket, "now": now},
        )
    res = db.execute(
        text(
            "UPDATE usage_quotas SET count = count + 1, updated_at = :now "
            "WHERE day_utc = :day AND bucket = :bucket AND scope_key = 'global' AND count < :lim"
        ),
        {"now": now, "day": day, "bucket": bucket, "lim": int(limit)},
    )
    return bool(res.rowcount and res.rowcount > 0)


def reserve_global_email_quota(
    db: Session,
    *,
    template_name: str,
    cfg: Settings | None = None,
    now: datetime | None = None,
) -> None:
    """Enforce two-tier atomic global daily AND monthly UTC email caps across all replicas.

    Daily caps:
      - `daily_global_email_total`: hard cap across ALL outbound emails (default 90/day).
      - `daily_global_email_non_reset`: cap for non-password-recovery emails (default 75/day),
        preserving `email_password_reset_reserved_daily` (default 15/day) strictly for password reset.
    Monthly UTC caps (protects Resend monthly allowance):
      - `monthly_global_email_total`: hard cap across ALL outbound emails (default 2500/month).
      - `monthly_global_email_non_reset`: cap for non-password-recovery emails (default 2200/month),
        preserving `email_password_reset_reserved_monthly` (default 300/month) for password reset.
    """
    c = cfg or default_settings
    ts = now or _utcnow()
    day_key = ts.strftime("%Y-%m-%d")
    month_key = ts.strftime("%Y-%m")
    total_limit = max(1, int(c.email_global_daily_limit))
    monthly_total_limit = max(1, int(getattr(c, "email_global_monthly_limit", 2500)))
    is_password_reset = template_name in {"password_reset_otp", "password_reset_confirmed"}

    if not is_password_reset:
        reserved = min(max(0, int(c.email_password_reset_reserved_daily)), total_limit - 1) if total_limit >= 6 else 0
        non_reset_limit = max(1, total_limit - reserved)
        if not _atomic_reserve_quota_in_tx(
            db, bucket="daily_global_email_non_reset", limit=non_reset_limit, now=ts, period_key=day_key
        ):
            raise EmailQuotaExceededError("daily_global_email_non_reset", non_reset_limit)

        monthly_reserved = (
            min(max(0, int(getattr(c, "email_password_reset_reserved_monthly", 300))), monthly_total_limit - 1)
            if monthly_total_limit >= 10
            else 0
        )
        monthly_non_reset_limit = max(1, monthly_total_limit - monthly_reserved)
        if not _atomic_reserve_quota_in_tx(
            db,
            bucket="monthly_global_email_non_reset",
            limit=monthly_non_reset_limit,
            now=ts,
            period_key=month_key,
        ):
            raise EmailQuotaExceededError("monthly_global_email_non_reset", monthly_non_reset_limit)

    if not _atomic_reserve_quota_in_tx(
        db, bucket="daily_global_email_total", limit=total_limit, now=ts, period_key=day_key
    ):
        raise EmailQuotaExceededError("daily_global_email_total", total_limit)

    if not _atomic_reserve_quota_in_tx(
        db, bucket="monthly_global_email_total", limit=monthly_total_limit, now=ts, period_key=month_key
    ):
        raise EmailQuotaExceededError("monthly_global_email_total", monthly_total_limit)


def enqueue_email_delivery(
    db: Session,
    *,
    user_id: str | None,
    recipient_email: str,
    rendered: RenderedEmail,
    idempotency_key: str,
    is_sensitive: bool = False,
    expires_at: datetime | None = None,
    cfg: Settings | None = None,
    enforce_global_quota: bool = True,
) -> tuple[EmailDeliveryOutbox, bool]:
    """Persist email delivery intent atomically in `email_delivery_outbox` (idempotent).

    When `is_sensitive=True`, rendered HTML and plain-text bodies are encrypted with
    AES-256-GCM using `EMAIL_OUTBOX_ENCRYPTION_KEY` before persistence and NEVER stored
    in plaintext columns.
    """
    existing = (
        db.query(EmailDeliveryOutbox)
        .filter(EmailDeliveryOutbox.idempotency_key == idempotency_key)
        .first()
    )
    if existing is not None:
        return existing, False
    c = cfg or default_settings
    now = _utcnow()
    if enforce_global_quota:
        reserve_global_email_quota(db, template_name=rendered.template_name, cfg=c, now=now)
    delivery_id = f"eml_{uuid.uuid4().hex[:12]}"
    norm_recipient = recipient_email.strip().lower()

    encrypted_blob: str | None = None
    key_version: str | None = None
    stored_html = rendered.html_body
    stored_text = rendered.text_body

    if is_sensitive:
        enc_key = get_outbox_encryption_key(c)
        aad = build_outbox_aad(
            delivery_id=delivery_id,
            idempotency_key=idempotency_key,
            template_name=rendered.template_name,
            recipient_email=norm_recipient,
        )
        key_version = c.email_outbox_encryption_key_version
        encrypted_blob = encrypt_outbox_payload(
            html_body=rendered.html_body,
            text_body=rendered.text_body,
            aad=aad,
            key=enc_key,
            key_version=key_version,
        )
        stored_html = ""
        stored_text = ""

    row = EmailDeliveryOutbox(
        delivery_id=delivery_id,
        idempotency_key=idempotency_key,
        user_id=user_id,
        recipient_email=norm_recipient,
        template_name=rendered.template_name,
        subject=rendered.subject,
        html_body=stored_html,
        text_body=stored_text,
        is_sensitive=is_sensitive,
        encrypted_payload=encrypted_blob,
        encryption_key_version=key_version,
        expires_at=expires_at,
        status="pending",
        provider="resend",
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.flush()
    return row, True


def _resolve_outbox_bodies(delivery: EmailDeliveryOutbox, *, cfg: Settings) -> tuple[str, str]:
    """Decrypt sensitive outbox bodies in memory immediately before Resend dispatch."""
    if not delivery.is_sensitive:
        return delivery.html_body, delivery.text_body
    if not delivery.encrypted_payload:
        raise OutboxDecryptionError("Sensitive outbox payload has already been purged or is missing.")
    enc_key = get_outbox_encryption_key(cfg)
    aad = build_outbox_aad(
        delivery_id=delivery.delivery_id,
        idempotency_key=delivery.idempotency_key,
        template_name=delivery.template_name,
        recipient_email=delivery.recipient_email,
    )
    return decrypt_outbox_payload(envelope=delivery.encrypted_payload, aad=aad, key=enc_key)


def dispatch_single_email(
    db: Session,
    delivery: EmailDeliveryOutbox,
    *,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
) -> bool:
    """Attempt to deliver one outbox row via the Resend REST API with `Idempotency-Key`.

    - Refuses to dispatch expired OTP/sensitive emails; marks them `expired` and purges payload.
    - Decrypts sensitive payloads strictly in memory and purges `encrypted_payload` upon HTTP 2xx.
    """
    c = cfg or default_settings
    now = _utcnow()
    if delivery.status in {"sent", "delivered"}:
        return True
    if delivery.status in _NON_DISPATCHABLE_STATUSES:
        return False
    if delivery.payload_purged_at is not None:
        delivery.status = "failed"
        delivery.next_retry_at = None
        delivery.claimed_by = None
        delivery.claim_expires_at = None
        delivery.last_error = "Outbox payload already purged; refusing resend."
        delivery.updated_at = now
        db.flush()
        return False
    if delivery.expires_at is not None and _as_utc(delivery.expires_at) <= now:
        delivery.status = "expired"
        delivery.next_retry_at = None
        delivery.claimed_by = None
        delivery.claim_expires_at = None
        delivery.last_error = "Delivery expired prior to dispatch."
        if delivery.is_sensitive:
            purge_outbox_payload(delivery, now=now)
        else:
            delivery.updated_at = now
        db.flush()
        return False

    if not c.resend_api_key.strip() or not c.resend_from_email.strip():
        delivery.last_error = "Resend provider is not configured (missing RESEND_API_KEY or RESEND_FROM_EMAIL)."
        delivery.claimed_by = None
        delivery.claim_expires_at = None
        delivery.updated_at = now
        db.flush()
        return False

    try:
        html_body, text_body = _resolve_outbox_bodies(delivery, cfg=c)
    except (OutboxDecryptionError, OutboxCryptoConfigError) as exc:
        delivery.status = "failed"
        delivery.next_retry_at = None
        delivery.claimed_by = None
        delivery.claim_expires_at = None
        delivery.last_error = f"Outbox payload decryption error: {type(exc).__name__}"
        delivery.updated_at = now
        db.flush()
        return False

    delivery.claimed_by = delivery.claimed_by or f"dispatch-{uuid.uuid4().hex[:8]}"
    delivery.claim_expires_at = now + timedelta(seconds=45)
    delivery.attempts = int(delivery.attempts or 0) + 1
    delivery.updated_at = now
    idempotency_key = delivery.idempotency_key
    recipient_email = delivery.recipient_email
    subject = delivery.subject
    # Commit claim & attempt increment BEFORE external HTTP I/O so no DB connection/lock is held during network wait
    db.commit()

    headers = {
        "Authorization": f"Bearer {c.resend_api_key.strip()}",
        "Content-Type": "application/json",
        "Idempotency-Key": idempotency_key,
    }
    payload = {
        "from": c.resend_from_email.strip(),
        "to": [recipient_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }
    try:
        if http_client is not None:
            resp = http_client.post(RESEND_SEND_URL, headers=headers, json=payload, timeout=10.0)
        else:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(RESEND_SEND_URL, headers=headers, json=payload)

        if 200 <= resp.status_code < 300:
            body = resp.json() if resp.content else {}
            delivery.status = "sent"
            delivery.provider_message_id = str(body.get("id") or "") or None
            delivery.last_error = None
            delivery.next_retry_at = None
            delivery.claimed_by = None
            delivery.claim_expires_at = None
            if delivery.is_sensitive:
                purge_outbox_payload(delivery, now=_utcnow())
            else:
                delivery.updated_at = _utcnow()
            db.flush()
            return True

        err_msg = f"Resend HTTP {resp.status_code}"
        delivery.last_error = err_msg
        delivery.claimed_by = None
        delivery.claim_expires_at = None
        if delivery.attempts >= delivery.max_attempts or (400 <= resp.status_code < 500 and resp.status_code != 429):
            delivery.status = "failed"
            delivery.next_retry_at = None
            if delivery.is_sensitive:
                purge_outbox_payload(delivery, now=_utcnow())
        else:
            is_short_lived = (
                delivery.expires_at is not None
                and (_as_utc(delivery.expires_at) - _utcnow()).total_seconds() <= 600
            )
            backoff_s = (
                min(45, 15 * (2 ** (delivery.attempts - 1)))
                if is_short_lived
                else min(900, 30 * (2 ** (delivery.attempts - 1)))
            )
            delivery.next_retry_at = _utcnow() + timedelta(seconds=backoff_s)
        delivery.updated_at = _utcnow()
        db.flush()
        return False
    except Exception as exc:
        delivery.last_error = f"Resend transport error: {type(exc).__name__}"
        delivery.claimed_by = None
        delivery.claim_expires_at = None
        if delivery.attempts >= delivery.max_attempts:
            delivery.status = "failed"
            delivery.next_retry_at = None
            if delivery.is_sensitive:
                purge_outbox_payload(delivery, now=_utcnow())
        else:
            is_short_lived = (
                delivery.expires_at is not None
                and (_as_utc(delivery.expires_at) - _utcnow()).total_seconds() <= 600
            )
            backoff_s = (
                min(45, 15 * (2 ** (delivery.attempts - 1)))
                if is_short_lived
                else min(900, 30 * (2 ** (delivery.attempts - 1)))
            )
            delivery.next_retry_at = _utcnow() + timedelta(seconds=backoff_s)
        delivery.updated_at = _utcnow()
        db.flush()
        return False


def claim_pending_email_deliveries(
    db: Session,
    *,
    worker_id: str,
    limit: int = 20,
    lease_seconds: int = 45,
) -> list[str]:
    """Atomically claim due pending outbox rows using `FOR UPDATE SKIP LOCKED` on PostgreSQL.

    Commits the claim lease before external Resend HTTP calls so DB locks are never held
    across network I/O and concurrent replicas cannot double-claim the same email.
    """
    now = _utcnow()
    lease_until = now + timedelta(seconds=max(10, int(lease_seconds)))
    q = (
        db.query(EmailDeliveryOutbox)
        .filter(
            EmailDeliveryOutbox.status == "pending",
            (EmailDeliveryOutbox.next_retry_at.is_(None) | (EmailDeliveryOutbox.next_retry_at <= now)),
            (EmailDeliveryOutbox.claim_expires_at.is_(None) | (EmailDeliveryOutbox.claim_expires_at <= now)),
        )
        .order_by(EmailDeliveryOutbox.created_at.asc())
        .limit(max(1, int(limit)))
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        q = q.with_for_update(skip_locked=True)
    rows = q.all()
    claimed_ids: list[str] = []
    for row in rows:
        row.claimed_by = worker_id[:128]
        row.claim_expires_at = lease_until
        row.updated_at = now
        claimed_ids.append(row.delivery_id)
    db.commit()
    return claimed_ids


def flush_email_outbox(
    db: Session,
    *,
    limit: int = 20,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
    worker_id: str | None = None,
) -> dict[str, int]:
    """Claim and dispatch due pending email deliveries from `email_delivery_outbox`."""
    claimer = worker_id or f"outbox-{uuid.uuid4().hex[:8]}"
    claimed_ids = claim_pending_email_deliveries(db, worker_id=claimer, limit=limit)
    sent = 0
    failed = 0
    expired = 0
    for delivery_id in claimed_ids:
        row = db.get(EmailDeliveryOutbox, delivery_id)
        if row is None:
            continue
        ok = dispatch_single_email(db, row, cfg=cfg, http_client=http_client)
        db.commit()
        if ok:
            sent += 1
        elif row.status == "expired":
            expired += 1
        else:
            failed += 1
    return {"checked": len(claimed_ids), "sent": sent, "failed": failed, "expired": expired}


def _resolve_qstash_email_retry_url(cfg: Settings) -> str:
    """Derive `/api/v1/internal/qstash/email-retry` from `QSTASH_DISPATCH_URL`."""
    base = (cfg.qstash_dispatch_url or "").strip().rstrip("/")
    if not base:
        return ""
    marker = "/api/v1/internal/qstash/dispatch"
    if base.endswith(marker):
        return base[: -len(marker)] + "/api/v1/internal/qstash/email-retry"
    return base + "/email-retry"


def schedule_qstash_email_retry(
    delivery_id: str,
    *,
    delay_seconds: int = 25,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
) -> bool:
    """Schedule one delayed QStash retry for a transiently failed OTP email (opaque ID only).

    Reuses existing QStash infrastructure at zero extra fixed cost so transient Resend
    outages recover in ~25 seconds rather than waiting for the 5-minute Azure watchdog.
    Never sends recipient email, OTP, or plaintext body to QStash.
    """
    c = cfg or default_settings
    if not c.qstash_enabled or not c.qstash_token.strip():
        return False
    dest_url = _resolve_qstash_email_retry_url(c)
    if not dest_url:
        return False
    publish_url = f"{QSTASH_PUBLISH_BASE}/{dest_url}"
    headers = {
        "Authorization": f"Bearer {c.qstash_token.strip()}",
        "Content-Type": "application/json",
        "Upstash-Delay": f"{max(5, int(delay_seconds))}s",
        "Upstash-Retries": "2",
        "Upstash-Deduplication-Id": f"email-retry-{delivery_id}",
    }
    payload = {"delivery_id": delivery_id}
    try:
        if http_client is not None:
            resp = http_client.post(publish_url, headers=headers, json=payload, timeout=5.0)
        else:
            with httpx.Client(timeout=5.0) as client:
                resp = client.post(publish_url, headers=headers, json=payload)
        return 200 <= resp.status_code < 300
    except Exception as exc:
        _LOG.warning("Failed to schedule QStash email retry for %s: %s", delivery_id, type(exc).__name__)
        return False


def dispatch_delivery_in_fresh_session(
    delivery_id: str,
    *,
    bind: Any,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
    allow_fast_retry: bool = True,
    allow_qstash_retry: bool = True,
) -> tuple[bool, str]:
    """Dispatch a committed outbox row using independent short-lived SQLAlchemy Sessions.

    `dispatch_single_email` commits & releases the DB connection before Resend HTTP I/O,
    and each retry step opens a fresh short session so no DB connection is ever held
    across HTTP waits or `time.sleep(1.5)`.
    """
    c = cfg or default_settings

    def _run_one() -> tuple[bool, str, bool, bool]:
        with Session(bind=bind, autoflush=False, autocommit=False, future=True) as thread_db:
            q = thread_db.query(EmailDeliveryOutbox).filter(EmailDeliveryOutbox.delivery_id == delivery_id)
            if thread_db.bind is not None and thread_db.bind.dialect.name == "postgresql":
                q = q.with_for_update()
            row = q.first()
            if row is None:
                return False, "missing", False, False
            ok = dispatch_single_email(thread_db, row, cfg=c, http_client=http_client)
            thread_db.commit()
            status = row.status
            has_provider = bool(c.resend_api_key.strip() and c.resend_from_email.strip())
            ttl_left = (
                (_as_utc(row.expires_at) - _utcnow()).total_seconds()
                if row.expires_at is not None
                else 0.0
            )
            can_fast = bool(
                not ok
                and has_provider
                and status == "pending"
                and row.is_sensitive
                and row.payload_purged_at is None
                and ttl_left > 15
                and row.attempts < row.max_attempts
            )
            can_qstash = bool(
                not ok
                and has_provider
                and status == "pending"
                and row.payload_purged_at is None
                and ttl_left > 30
            )
            return ok, status, can_fast, can_qstash

    ok, status, can_fast, can_qstash = _run_one()
    if not ok and allow_fast_retry and can_fast:
        time.sleep(1.5)
        ok, status, _, can_qstash = _run_one()
    if not ok and allow_qstash_retry and can_qstash:
        schedule_qstash_email_retry(delivery_id, delay_seconds=25, cfg=c)
    return ok, status


async def dispatch_delivery_nonblocking(
    delivery_id: str,
    *,
    bind: Any,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
    allow_fast_retry: bool = True,
    allow_qstash_retry: bool = True,
) -> tuple[bool, str]:
    """Run Resend HTTP dispatch off the FastAPI event loop with bounded concurrency."""
    c = cfg or default_settings
    limiter = _get_dispatch_limiter(getattr(c, "email_dispatch_max_concurrency", 8))
    return await anyio.to_thread.run_sync(
        lambda: dispatch_delivery_in_fresh_session(
            delivery_id,
            bind=bind,
            cfg=c,
            http_client=http_client,
            allow_fast_retry=allow_fast_retry,
            allow_qstash_retry=allow_qstash_retry,
        ),
        limiter=limiter,
    )


def _flush_email_outbox_in_fresh_session(
    *,
    bind: Any,
    limit: int = 20,
    cfg: Settings | None = None,
    worker_id: str | None = None,
) -> dict[str, int]:
    with Session(bind=bind, autoflush=False, autocommit=False, future=True) as thread_db:
        return flush_email_outbox(thread_db, limit=limit, cfg=cfg, worker_id=worker_id)


async def flush_email_outbox_nonblocking(
    *,
    bind: Any,
    limit: int = 20,
    cfg: Settings | None = None,
    worker_id: str | None = None,
) -> dict[str, int]:
    """Flush pending email outbox rows off the FastAPI event loop with bounded concurrency."""
    c = cfg or default_settings
    limiter = _get_dispatch_limiter(getattr(c, "email_dispatch_max_concurrency", 8))
    return await anyio.to_thread.run_sync(
        lambda: _flush_email_outbox_in_fresh_session(bind=bind, limit=limit, cfg=c, worker_id=worker_id),
        limiter=limiter,
    )


def cleanup_expired_auth_records(db: Session, *, retention_days: int = 30, now: datetime | None = None) -> dict[str, int]:
    """Prune expired/consumed OTP challenges, reset tokens, and terminal outbox rows older than retention_days.

    Deletes in strict foreign-key order (PasswordResetAuthorization -> EmailOTPChallenge -> EmailDeliveryOutbox)
    and never deletes active/unexpired authentication records or user accounts.
    """
    from database.models import PasswordResetAuthorization

    ts = now or _utcnow()
    cutoff = ts - timedelta(days=max(7, int(retention_days)))

    # 1. Child table first: PasswordResetAuthorization references email_otp_challenges.challenge_id
    reset_deleted = (
        db.query(PasswordResetAuthorization)
        .filter(
            PasswordResetAuthorization.created_at < cutoff,
            (
                PasswordResetAuthorization.used_at.isnot(None)
                | (PasswordResetAuthorization.expires_at < cutoff)
            ),
        )
        .delete(synchronize_session=False)
    )
    # 2. EmailOTPChallenge (only rows no longer referenced by PasswordResetAuthorization)
    referenced_challenge_ids = (
        db.query(PasswordResetAuthorization.challenge_id)
        .filter(PasswordResetAuthorization.challenge_id.isnot(None))
        .subquery()
    )
    otp_deleted = (
        db.query(EmailOTPChallenge)
        .filter(
            EmailOTPChallenge.created_at < cutoff,
            ~EmailOTPChallenge.challenge_id.in_(referenced_challenge_ids),
            (
                EmailOTPChallenge.used_at.isnot(None)
                | EmailOTPChallenge.invalidated_at.isnot(None)
                | (EmailOTPChallenge.expires_at < cutoff)
            ),
        )
        .delete(synchronize_session=False)
    )
    # 3. EmailDeliveryOutbox (only terminal/sent rows not referenced by surviving OTP challenges)
    referenced_delivery_ids = (
        db.query(EmailOTPChallenge.delivery_id)
        .filter(EmailOTPChallenge.delivery_id.isnot(None))
        .subquery()
    )
    outbox_deleted = (
        db.query(EmailDeliveryOutbox)
        .filter(
            EmailDeliveryOutbox.created_at < cutoff,
            ~EmailDeliveryOutbox.delivery_id.in_(referenced_delivery_ids),
            EmailDeliveryOutbox.status.in_(tuple(_TERMINAL_OUTBOX_STATUSES | {"sent"})),
        )
        .delete(synchronize_session=False)
    )
    db.commit()
    return {
        "otp_challenges_pruned": int(otp_deleted or 0),
        "reset_authorizations_pruned": int(reset_deleted or 0),
        "outbox_rows_pruned": int(outbox_deleted or 0),
    }


def verify_resend_webhook_signature(
    *,
    raw_body: bytes,
    svix_id: str,
    svix_timestamp: str,
    svix_signature: str,
    webhook_secret: str,
    now_ts: int | None = None,
) -> bool:
    """Verify Resend (Svix) HMAC-SHA256 webhook signature with 5-minute replay protection."""
    if not (svix_id and svix_timestamp and svix_signature and webhook_secret):
        return False
    try:
        ts_int = int(svix_timestamp.strip())
    except ValueError:
        return False
    current = int(time.time()) if now_ts is None else int(now_ts)
    if abs(current - ts_int) > WEBHOOK_TOLERANCE_SECONDS:
        return False

    secret_part = webhook_secret.strip()
    if secret_part.startswith("whsec_"):
        secret_part = secret_part[len("whsec_"):]
    try:
        key_bytes = base64.b64decode(secret_part)
    except Exception:
        return False

    signed_content = f"{svix_id.strip()}.{svix_timestamp.strip()}.".encode("utf-8") + raw_body
    expected_digest = base64.b64encode(hmac.new(key_bytes, signed_content, hashlib.sha256).digest()).decode("ascii")

    for part in svix_signature.split():
        if "," not in part:
            continue
        ver, sig = part.split(",", 1)
        if ver == "v1" and hmac.compare_digest(expected_digest, sig):
            return True
    return False


def process_resend_webhook_event(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Idempotently record Resend delivery lifecycle webhook events."""
    if not isinstance(payload, dict):
        return {"processed": False, "reason": "invalid_payload"}
    event_type = str(payload.get("type") or "").strip().lower()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    msg_id = str(data.get("email_id") or data.get("id") or "").strip()
    if not msg_id:
        return {"processed": False, "reason": "missing_email_id"}

    q = db.query(EmailDeliveryOutbox).filter(EmailDeliveryOutbox.provider_message_id == msg_id)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        q = q.with_for_update()
    row = q.first()
    if row is None:
        return {"processed": False, "reason": "unknown_message_id"}

    mapping = {
        "email.sent": "sent",
        "email.delivery_delayed": "delivery_delayed",
        "email.delivered": "delivered",
        "email.bounced": "bounced",
        "email.complained": "complained",
        "email.failed": "failed",
        "email.canceled": "canceled",
    }
    next_status = mapping.get(event_type)
    if next_status is None:
        return {"processed": False, "reason": "ignored_event_type", "event_type": event_type}

    now = _utcnow()
    # Strict monotonic delivery-state transition guard:
    # - Never regress any terminal state back to pending/sent/delivery_delayed or overwrite delivered with bounced/failed.
    # - Allow delivered -> complained (valid post-delivery spam complaint).
    if row.status == next_status:
        return {"processed": True, "idempotent_noop": True, "status": row.status}
    if row.status in _TERMINAL_OUTBOX_STATUSES:
        if not (row.status == "delivered" and next_status == "complained"):
            return {"processed": True, "idempotent_noop": True, "status": row.status}
    if next_status == "delivery_delayed" and row.payload_purged_at is not None:
        return {"processed": True, "idempotent_noop": True, "status": row.status}
    if next_status == "sent" and row.status == "delivery_delayed":
        return {"processed": True, "idempotent_noop": True, "status": row.status}

    row.status = next_status
    row.updated_at = now
    if next_status == "delivered" and row.delivered_at is None:
        row.delivered_at = now
    if next_status in {"bounced", "complained", "failed", "canceled"}:
        row.last_error = f"Webhook event: {event_type}"
    db.commit()
    return {"processed": True, "delivery_id": row.delivery_id, "status": row.status}


def get_email_provider_status(db: Session, *, cfg: Settings | None = None) -> dict[str, Any]:
    """Report honest Resend operational status without leaking credentials or sender secrets."""
    c = cfg or default_settings
    has_key = bool(c.resend_api_key.strip())
    has_sender = bool(c.resend_from_email.strip())
    if not has_key or not has_sender:
        return {
            "status": "not_configured",
            "provider": "resend",
            "verification_required": bool(c.email_verification_required),
            "configured": False,
            "details": {
                "api_key_configured": has_key,
                "from_email_configured": has_sender,
                "webhook_secret_configured": bool(c.resend_webhook_secret.strip()),
            },
        }

    try:
        recent_failed = (
            db.query(EmailDeliveryOutbox)
            .filter(EmailDeliveryOutbox.status.in_(("failed", "bounced")))
            .count()
        )
        pending_backlog = (
            db.query(EmailDeliveryOutbox)
            .filter(EmailDeliveryOutbox.status == "pending", EmailDeliveryOutbox.attempts >= 2)
            .count()
        )
    except Exception:
        return {
            "status": "unavailable",
            "provider": "resend",
            "verification_required": bool(c.email_verification_required),
            "configured": True,
            "details": {"reason": "outbox_query_unavailable"},
        }

    status = "degraded" if (pending_backlog > 0 or recent_failed >= 5) else "configured"
    return {
        "status": status,
        "provider": "resend",
        "verification_required": bool(c.email_verification_required),
        "configured": True,
        "details": {
            "api_key_configured": True,
            "from_email_configured": True,
            "webhook_secret_configured": bool(c.resend_webhook_secret.strip()),
            "pending_retry_backlog": int(pending_backlog),
            "recent_failed_or_bounced": int(recent_failed),
        },
    }


def enqueue_and_try_send_verification(
    db: Session,
    *,
    user: UserAccount,
    is_reminder: bool = False,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
    dispatch_immediately: bool = True,
) -> tuple[EmailVerificationToken, EmailDeliveryOutbox, bool]:
    """Create hashed verification token, enqueue branded email in outbox, and optionally send."""
    c = cfg or default_settings
    ttl_s = max(60, int(c.email_verification_token_ttl_seconds))
    token_row, raw_token = create_verification_token(db, user_id=user.user_id, ttl_seconds=ttl_s)
    verify_url = build_verification_url(raw_token, cfg=c)
    ttl_min = max(1, ttl_s // 60)
    rendered = (
        render_verification_reminder_email(display_name=user.display_name, verify_url=verify_url, ttl_minutes=ttl_min)
        if is_reminder
        else render_account_verification_email(display_name=user.display_name, verify_url=verify_url, ttl_minutes=ttl_min)
    )
    delivery, _ = enqueue_email_delivery(
        db,
        user_id=user.user_id,
        recipient_email=user.email,
        rendered=rendered,
        idempotency_key=f"verify:{token_row.token_id}",
        is_sensitive=bool(c.email_outbox_encryption_key.strip()),
        expires_at=token_row.expires_at,
        cfg=c,
    )
    db.commit()
    if not dispatch_immediately:
        return token_row, delivery, False
    sent_now = dispatch_single_email(db, delivery, cfg=c, http_client=http_client)
    db.commit()
    return token_row, delivery, sent_now


def enqueue_and_try_send_confirmation(
    db: Session,
    *,
    user: UserAccount,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
    dispatch_immediately: bool = True,
) -> tuple[EmailDeliveryOutbox, bool]:
    c = cfg or default_settings
    app_url = (c.app_public_url or "http://localhost:5173").strip()
    rendered = render_verification_confirmed_email(display_name=user.display_name, app_url=app_url)
    delivery, _ = enqueue_email_delivery(
        db,
        user_id=user.user_id,
        recipient_email=user.email,
        rendered=rendered,
        idempotency_key=f"verified-confirm:{user.user_id}",
        cfg=c,
    )
    db.commit()
    if not dispatch_immediately:
        return delivery, False
    sent_now = dispatch_single_email(db, delivery, cfg=c, http_client=http_client)
    db.commit()
    return delivery, sent_now
