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

import httpx
from sqlalchemy.orm import Session

from backend.app.config.settings import Settings, settings as default_settings
from backend.app.email.templates import (
    RenderedEmail,
    render_account_verification_email,
    render_verification_confirmed_email,
    render_verification_reminder_email,
)
from database.models import EmailDeliveryOutbox, EmailVerificationToken, UserAccount

_LOG = logging.getLogger("codedna.email")
RESEND_SEND_URL = "https://api.resend.com/emails"
WEBHOOK_TOLERANCE_SECONDS = 300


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
    # Invalidate any other outstanding tokens for this user.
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
    db.flush()
    return user, "verified"


def build_verification_url(raw_token: str, *, cfg: Settings | None = None) -> str:
    c = cfg or default_settings
    base = (c.app_public_url or "http://localhost:5173").strip().rstrip("/")
    return f"{base}/verify-email?token={raw_token}"


def enqueue_email_delivery(
    db: Session,
    *,
    user_id: str | None,
    recipient_email: str,
    rendered: RenderedEmail,
    idempotency_key: str,
) -> tuple[EmailDeliveryOutbox, bool]:
    """Persist email delivery intent atomically in `email_delivery_outbox` (idempotent)."""
    existing = (
        db.query(EmailDeliveryOutbox)
        .filter(EmailDeliveryOutbox.idempotency_key == idempotency_key)
        .first()
    )
    if existing is not None:
        return existing, False
    now = _utcnow()
    row = EmailDeliveryOutbox(
        delivery_id=f"eml_{uuid.uuid4().hex[:12]}",
        idempotency_key=idempotency_key,
        user_id=user_id,
        recipient_email=recipient_email.strip().lower(),
        template_name=rendered.template_name,
        subject=rendered.subject,
        html_body=rendered.html_body,
        text_body=rendered.text_body,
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


def dispatch_single_email(
    db: Session,
    delivery: EmailDeliveryOutbox,
    *,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
) -> bool:
    """Attempt to deliver one outbox row via the Resend REST API with `Idempotency-Key`."""
    c = cfg or default_settings
    now = _utcnow()
    if delivery.status in {"sent", "delivered"}:
        return True
    if not c.resend_api_key.strip() or not c.resend_from_email.strip():
        delivery.last_error = "Resend provider is not configured (missing RESEND_API_KEY or RESEND_FROM_EMAIL)."
        delivery.updated_at = now
        db.flush()
        return False

    delivery.attempts = int(delivery.attempts or 0) + 1
    delivery.updated_at = now
    headers = {
        "Authorization": f"Bearer {c.resend_api_key.strip()}",
        "Content-Type": "application/json",
        "Idempotency-Key": delivery.idempotency_key,
    }
    payload = {
        "from": c.resend_from_email.strip(),
        "to": [delivery.recipient_email],
        "subject": delivery.subject,
        "html": delivery.html_body,
        "text": delivery.text_body,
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
            delivery.updated_at = _utcnow()
            db.flush()
            return True

        err_msg = f"Resend HTTP {resp.status_code}"
        delivery.last_error = err_msg
        if delivery.attempts >= delivery.max_attempts or (400 <= resp.status_code < 500 and resp.status_code != 429):
            delivery.status = "failed"
            delivery.next_retry_at = None
        else:
            backoff_s = min(900, 30 * (2 ** (delivery.attempts - 1)))
            delivery.next_retry_at = _utcnow() + timedelta(seconds=backoff_s)
        delivery.updated_at = _utcnow()
        db.flush()
        return False
    except Exception as exc:
        delivery.last_error = f"Resend transport error: {type(exc).__name__}"
        if delivery.attempts >= delivery.max_attempts:
            delivery.status = "failed"
            delivery.next_retry_at = None
        else:
            backoff_s = min(900, 30 * (2 ** (delivery.attempts - 1)))
            delivery.next_retry_at = _utcnow() + timedelta(seconds=backoff_s)
        delivery.updated_at = _utcnow()
        db.flush()
        return False


def flush_email_outbox(
    db: Session,
    *,
    limit: int = 20,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, int]:
    """Retry due pending email deliveries from `email_delivery_outbox`."""
    now = _utcnow()
    rows = (
        db.query(EmailDeliveryOutbox)
        .filter(
            EmailDeliveryOutbox.status == "pending",
            (EmailDeliveryOutbox.next_retry_at.is_(None) | (EmailDeliveryOutbox.next_retry_at <= now)),
        )
        .order_by(EmailDeliveryOutbox.created_at.asc())
        .limit(max(1, int(limit)))
        .all()
    )
    sent = 0
    failed = 0
    for row in rows:
        if dispatch_single_email(db, row, cfg=cfg, http_client=http_client):
            sent += 1
        else:
            failed += 1
    db.commit()
    return {"checked": len(rows), "sent": sent, "failed": failed}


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
    event_type = str(payload.get("type") or "").strip().lower()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    msg_id = str(data.get("email_id") or data.get("id") or "").strip()
    if not msg_id:
        return {"processed": False, "reason": "missing_email_id"}

    row = (
        db.query(EmailDeliveryOutbox)
        .filter(EmailDeliveryOutbox.provider_message_id == msg_id)
        .first()
    )
    if row is None:
        return {"processed": False, "reason": "unknown_message_id"}

    mapping = {
        "email.delivered": "delivered",
        "email.bounced": "bounced",
        "email.complained": "complained",
        "email.delivery_delayed": "pending",
        "email.failed": "failed",
    }
    next_status = mapping.get(event_type)
    if next_status is None:
        return {"processed": False, "reason": "ignored_event_type", "event_type": event_type}

    now = _utcnow()
    # Idempotent: do not regress a delivered record on out-of-order delayed event.
    if row.status == "delivered" and next_status == "pending":
        return {"processed": True, "idempotent_noop": True, "status": row.status}

    row.status = next_status
    row.updated_at = now
    if next_status == "delivered" and row.delivered_at is None:
        row.delivered_at = now
    if next_status in {"bounced", "complained", "failed"}:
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
) -> tuple[EmailVerificationToken, EmailDeliveryOutbox, bool]:
    """Create hashed verification token, enqueue branded email in outbox, and attempt non-blocking send."""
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
    )
    db.commit()
    sent_now = dispatch_single_email(db, delivery, cfg=c, http_client=http_client)
    db.commit()
    return token_row, delivery, sent_now


def enqueue_and_try_send_confirmation(
    db: Session,
    *,
    user: UserAccount,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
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
    )
    db.commit()
    sent_now = dispatch_single_email(db, delivery, cfg=c, http_client=http_client)
    db.commit()
    return delivery, sent_now
