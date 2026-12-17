"""Production-grade transactional email OTP challenge & password-recovery service.

Security invariants:
  - CSPRNG 6-digit numeric OTPs via `secrets.randbelow(1_000_000)` preserving leading zeros.
  - HMAC-SHA256 digest bound to `key_version:challenge_id:user_id:purpose:otp` with
    `EMAIL_OTP_HMAC_SECRET` (>= 32 bytes) and constant-time `hmac.compare_digest()`.
  - Never logs or returns raw OTPs.
  - PostgreSQL row-level locking (`FOR UPDATE`) for multi-replica concurrency safety:
    - Serializes challenge issuance / resends per user.
    - Atomically commits failed attempt increments even on error responses.
    - Guarantees single-use consumption (concurrent submissions cannot double-verify).
  - Sensitive OTP email payloads are AES-256-GCM encrypted in `email_delivery_outbox`
    in the same database transaction as the challenge, and dispatched outside DB locks.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.config.settings import Settings, settings as default_settings
from backend.app.email.crypto import (
    OutboxCryptoConfigError,
    get_otp_hmac_secret,
    validate_otp_production_secrets,
)
from backend.app.email.resend_service import (
    EmailQuotaExceededError,
    dispatch_single_email,
    enqueue_email_delivery,
    purge_outbox_payload,
)
from backend.app.email.templates import (
    render_password_reset_confirmed_email,
    render_password_reset_otp_email,
    render_signup_otp_email,
    render_verification_confirmed_email,
)
from database.models import (
    EmailDeliveryOutbox,
    EmailOTPChallenge,
    EmailVerificationToken,
    PasswordResetAuthorization,
    UserAccount,
    UserSession,
)

_LOG = logging.getLogger("codedna.otp")

OTP_PURPOSE_SIGNUP = "signup_verification"
OTP_PURPOSE_PASSWORD_RESET = "password_reset"
VALID_OTP_PURPOSES = {OTP_PURPOSE_SIGNUP, OTP_PURPOSE_PASSWORD_RESET}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _is_pg(db: Session) -> bool:
    return db.bind is not None and db.bind.dialect.name == "postgresql"


def generate_otp() -> str:
    """Generate a cryptographically secure 6-digit numeric OTP, preserving leading zeros."""
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_otp(
    *,
    otp: str,
    challenge_id: str,
    user_id: str,
    purpose: str,
    secret: bytes,
    key_version: str = "v1",
) -> str:
    """Compute purpose-, user-, and challenge-bound HMAC-SHA256 digest of a 6-digit OTP."""
    message = f"{key_version}:{challenge_id}:{user_id}:{purpose}:{otp}".encode("utf-8")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def verify_otp_digest(
    *,
    otp: str,
    challenge_id: str,
    user_id: str,
    purpose: str,
    expected_hash: str,
    secret: bytes,
    key_version: str = "v1",
) -> bool:
    """Verify an OTP against its stored HMAC-SHA256 digest in constant time."""
    if not isinstance(otp, str) or len(otp) != 6 or not otp.isdigit():
        return False
    computed = hash_otp(
        otp=otp,
        challenge_id=challenge_id,
        user_id=user_id,
        purpose=purpose,
        secret=secret,
        key_version=key_version,
    )
    return hmac.compare_digest(computed, expected_hash)


def mask_email(email: str) -> str:
    """Return a privacy-preserving masked email such as `so***@codedna.in`."""
    cleaned = (email or "").strip()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", 1)
    if len(local) <= 1:
        masked_local = "*"
    elif len(local) == 2:
        masked_local = f"{local[0]}*"
    else:
        masked_local = f"{local[:2]}***"
    return f"{masked_local}@{domain}"


@dataclass(frozen=True)
class OTPIssueError(Exception):
    code: str
    message: str
    status_code: int
    retry_after_seconds: int | None = None


@dataclass(frozen=True)
class OTPIssueResult:
    challenge: EmailOTPChallenge
    delivery: EmailDeliveryOutbox
    dispatched_now: bool
    expires_in: int
    resend_available_in: int


@dataclass(frozen=True)
class OTPVerifyResult:
    ok: bool
    reason: str  # verified|invalid_code|expired|already_used|invalidated|max_attempts|cumulative_limit|not_found
    user: UserAccount | None = None
    challenge: EmailOTPChallenge | None = None
    remaining_attempts: int | None = None
    reset_token: str | None = None
    reset_expires_in: int | None = None


def _invalidate_active_challenges(
    db: Session,
    *,
    user_id: str,
    purpose: str,
    reason: str,
    now: datetime,
    exclude_challenge_id: str | None = None,
) -> int:
    q = db.query(EmailOTPChallenge).filter(
        EmailOTPChallenge.user_id == user_id,
        EmailOTPChallenge.purpose == purpose,
        EmailOTPChallenge.used_at.is_(None),
        EmailOTPChallenge.invalidated_at.is_(None),
    )
    if exclude_challenge_id:
        q = q.filter(EmailOTPChallenge.challenge_id != exclude_challenge_id)
    active = q.all()
    for ch in active:
        ch.invalidated_at = now
        ch.invalidation_reason = reason
        ch.updated_at = now
        if ch.delivery_id:
            outbox = db.get(EmailDeliveryOutbox, ch.delivery_id)
            if outbox is not None and outbox.status == "pending":
                outbox.status = "expired"
                outbox.next_retry_at = None
                outbox.last_error = f"Superseded/invalidated ({reason})"
                purge_outbox_payload(outbox, now=now)
    return len(active)


def _invalidate_legacy_verification_tokens(db: Session, *, user_id: str, now: datetime) -> None:
    (
        db.query(EmailVerificationToken)
        .filter(
            EmailVerificationToken.user_id == user_id,
            EmailVerificationToken.used_at.is_(None),
            EmailVerificationToken.invalidated_at.is_(None),
        )
        .update({EmailVerificationToken.invalidated_at: now}, synchronize_session=False)
    )


def issue_otp_challenge(
    db: Session,
    *,
    user: UserAccount,
    purpose: str,
    cfg: Settings | None = None,
    is_resend: bool = False,
    http_client: httpx.Client | None = None,
    dispatch_immediately: bool = True,
    preclaim_for_async: bool = False,
) -> OTPIssueResult:
    """Atomically create a new HMAC-protected OTP challenge and encrypted outbox record.

    Enforces cooldown, resend window limit, per-user daily cap, and global daily email cap.
    Commits DB state before performing external Resend HTTP dispatch.
    """
    if purpose not in VALID_OTP_PURPOSES:
        raise ValueError(f"Unsupported OTP purpose: {purpose}")
    c = cfg or default_settings
    validate_otp_production_secrets(c)
    hmac_secret = get_otp_hmac_secret(c)
    now = _utcnow()

    # 1. Serialize per-user issuance with a row-level lock on UserAccount
    user_q = db.query(UserAccount).filter(UserAccount.user_id == user.user_id)
    if _is_pg(db):
        user_q = user_q.with_for_update()
    locked_user = user_q.first()
    if locked_user is None or not locked_user.is_active:
        raise OTPIssueError(
            code="ACCOUNT_UNAVAILABLE",
            message="Account is not available for verification.",
            status_code=400,
        )

    # 2. Enforce resend cooldown & rolling window limits
    latest = (
        db.query(EmailOTPChallenge)
        .filter(
            EmailOTPChallenge.user_id == locked_user.user_id,
            EmailOTPChallenge.purpose == purpose,
        )
        .order_by(EmailOTPChallenge.created_at.desc())
        .first()
    )
    if latest is not None and (is_resend or purpose == OTP_PURPOSE_PASSWORD_RESET):
        elapsed = (now - _as_utc(latest.created_at)).total_seconds()
        if elapsed < c.email_otp_resend_cooldown_seconds:
            retry_after = max(1, int(round(c.email_otp_resend_cooldown_seconds - elapsed)))
            raise OTPIssueError(
                code="OTP_RESEND_COOLDOWN",
                message=f"Please wait {retry_after} seconds before requesting a new verification code.",
                status_code=429,
                retry_after_seconds=retry_after,
            )

    window_start = now - timedelta(seconds=max(60, c.email_otp_resend_window_seconds))
    recent_count = (
        db.query(func.count(EmailOTPChallenge.challenge_id))
        .filter(
            EmailOTPChallenge.user_id == locked_user.user_id,
            EmailOTPChallenge.purpose == purpose,
            EmailOTPChallenge.created_at >= window_start,
        )
        .scalar()
        or 0
    )
    # Initial signup counts as 1; allow up to (1 + resend_limit) total in window
    max_in_window = c.email_otp_resend_limit + (1 if not is_resend else 0)
    if is_resend and recent_count >= (c.email_otp_resend_limit + 1):
        raise OTPIssueError(
            code="OTP_RESEND_RATE_LIMITED",
            message="Too many verification code requests. Please wait before trying again.",
            status_code=429,
            retry_after_seconds=c.email_otp_resend_window_seconds,
        )
    if not is_resend and recent_count >= max_in_window + 2:
        raise OTPIssueError(
            code="OTP_RATE_LIMITED",
            message="Too many verification code requests. Please wait before trying again.",
            status_code=429,
            retry_after_seconds=c.email_otp_resend_window_seconds,
        )

    # 3. Daily per-user and global Resend expenditure safeguards
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    user_daily = (
        db.query(func.count(EmailOTPChallenge.challenge_id))
        .filter(
            EmailOTPChallenge.user_id == locked_user.user_id,
            EmailOTPChallenge.created_at >= day_start,
        )
        .scalar()
        or 0
    )
    if user_daily >= c.email_otp_daily_user_limit:
        raise OTPIssueError(
            code="OTP_DAILY_LIMIT_EXCEEDED",
            message="Daily verification code limit reached. Please try again tomorrow.",
            status_code=429,
            retry_after_seconds=3600,
        )

    # 4. Invalidate prior active challenges & purge their pending outbox payloads
    _invalidate_active_challenges(
        db,
        user_id=locked_user.user_id,
        purpose=purpose,
        reason="superseded_by_resend" if is_resend else "superseded_by_new_challenge",
        now=now,
    )
    db.flush()

    # 5. Generate fresh CSPRNG OTP, HMAC digest, and encrypted outbox record in ONE transaction
    #    (atomic two-tier global daily email quota is enforced inside enqueue_email_delivery)
    ttl_seconds = max(60, int(c.email_otp_ttl_seconds))
    ttl_minutes = max(1, ttl_seconds // 60)
    challenge_id = f"otp_{uuid.uuid4().hex[:16]}"
    raw_otp = generate_otp()
    otp_digest = hash_otp(
        otp=raw_otp,
        challenge_id=challenge_id,
        user_id=locked_user.user_id,
        purpose=purpose,
        secret=hmac_secret,
        key_version=c.email_otp_hmac_key_version,
    )
    expires_at = now + timedelta(seconds=ttl_seconds)

    if purpose == OTP_PURPOSE_SIGNUP:
        rendered = render_signup_otp_email(
            display_name=locked_user.display_name,
            otp_code=raw_otp,
            ttl_minutes=ttl_minutes,
        )
    else:
        rendered = render_password_reset_otp_email(
            display_name=locked_user.display_name,
            otp_code=raw_otp,
            ttl_minutes=ttl_minutes,
        )

    try:
        delivery, _ = enqueue_email_delivery(
            db,
            user_id=locked_user.user_id,
            recipient_email=locked_user.email,
            rendered=rendered,
            idempotency_key=f"codedna-{purpose}-{challenge_id}",
            is_sensitive=True,
            expires_at=expires_at,
            cfg=c,
        )
    except EmailQuotaExceededError as exc:
        db.rollback()
        _LOG.error("Atomic global email quota exhausted: %s", exc)
        raise OTPIssueError(
            code="EMAIL_SERVICE_CAPACITY_LIMIT",
            message="Email verification is temporarily busy. Please try again shortly.",
            status_code=503,
            retry_after_seconds=300,
        ) from exc
    challenge = EmailOTPChallenge(
        challenge_id=challenge_id,
        user_id=locked_user.user_id,
        purpose=purpose,
        otp_hash=otp_digest,
        key_version=c.email_otp_hmac_key_version,
        created_at=now,
        expires_at=expires_at,
        attempts=0,
        max_attempts=max(1, int(c.email_otp_max_attempts)),
        delivery_id=delivery.delivery_id,
        updated_at=now,
    )
    db.add(challenge)
    if dispatch_immediately or preclaim_for_async:
        # Pre-claim outbox lease before committing so concurrent reconcilers cannot double-dispatch
        delivery.claimed_by = "inline-otp-dispatch" if dispatch_immediately else "async-otp-dispatch"
        delivery.claim_expires_at = now + timedelta(seconds=45)
    # Commit BEFORE any external HTTP call so DB locks are never held during Resend network I/O
    db.commit()
    db.refresh(challenge)
    db.refresh(delivery)

    dispatched_now = False
    if dispatch_immediately:
        dispatched_now = dispatch_single_email(db, delivery, cfg=c, http_client=http_client)
        db.commit()
        db.refresh(delivery)

    _LOG.info(
        "Issued OTP challenge purpose=%s challenge_id=%s dispatched=%s",
        purpose,
        challenge.challenge_id,
        dispatched_now,
    )
    return OTPIssueResult(
        challenge=challenge,
        delivery=delivery,
        dispatched_now=dispatched_now,
        expires_in=ttl_seconds,
        resend_available_in=c.email_otp_resend_cooldown_seconds,
    )


def verify_otp_challenge(
    db: Session,
    *,
    challenge_id: str,
    otp: str,
    expected_purpose: str,
    cfg: Settings | None = None,
) -> OTPVerifyResult:
    """Atomically verify and consume a single-use 6-digit OTP challenge.

    Failed attempt increments are ALWAYS committed even when returning an error result.
    Concurrent requests for the same challenge are serialized via `SELECT ... FOR UPDATE`.
    """
    c = cfg or default_settings
    hmac_secret = get_otp_hmac_secret(c)
    cleaned_id = (challenge_id or "").strip()
    cleaned_otp = (otp or "").strip()
    if not cleaned_id:
        return OTPVerifyResult(ok=False, reason="not_found")

    now = _utcnow()
    # Enforce canonical lock order (UserAccount -> EmailOTPChallenge) to prevent AB-BA deadlocks
    # with issue_otp_challenge on PostgreSQL.
    target_user_id = (
        db.query(EmailOTPChallenge.user_id)
        .filter(EmailOTPChallenge.challenge_id == cleaned_id)
        .scalar()
    )
    if not target_user_id:
        return OTPVerifyResult(ok=False, reason="not_found")
    user_lock_q = db.query(UserAccount).filter(UserAccount.user_id == target_user_id)
    if _is_pg(db):
        user_lock_q = user_lock_q.with_for_update()
    locked_user = user_lock_q.first()
    if locked_user is None or not locked_user.is_active:
        db.rollback()
        return OTPVerifyResult(ok=False, reason="not_found")

    q = db.query(EmailOTPChallenge).filter(EmailOTPChallenge.challenge_id == cleaned_id)
    if _is_pg(db):
        q = q.with_for_update()
    challenge = q.first()
    if challenge is None or challenge.purpose != expected_purpose:
        db.rollback()
        return OTPVerifyResult(ok=False, reason="not_found")
    if challenge.used_at is not None:
        return OTPVerifyResult(ok=False, reason="already_used", challenge=challenge, remaining_attempts=0)
    if challenge.invalidated_at is not None:
        return OTPVerifyResult(ok=False, reason="invalidated", challenge=challenge, remaining_attempts=0)
    if _as_utc(challenge.expires_at) <= now:
        challenge.invalidated_at = now
        challenge.invalidation_reason = "expired"
        challenge.updated_at = now
        db.commit()
        return OTPVerifyResult(ok=False, reason="expired", challenge=challenge, remaining_attempts=0)
    if challenge.attempts >= challenge.max_attempts:
        return OTPVerifyResult(ok=False, reason="max_attempts", challenge=challenge, remaining_attempts=0)

    # Enforce cumulative failed attempts across replacement challenges in the rolling window
    window_start = now - timedelta(seconds=max(60, c.email_otp_resend_window_seconds))
    cumulative_attempts = (
        db.query(func.coalesce(func.sum(EmailOTPChallenge.attempts), 0))
        .filter(
            EmailOTPChallenge.user_id == challenge.user_id,
            EmailOTPChallenge.purpose == expected_purpose,
            EmailOTPChallenge.created_at >= window_start,
        )
        .scalar()
        or 0
    )
    if int(cumulative_attempts) >= c.email_otp_cumulative_max_attempts_window:
        challenge.invalidated_at = now
        challenge.invalidation_reason = "cumulative_attempts_exceeded"
        challenge.updated_at = now
        db.commit()
        return OTPVerifyResult(ok=False, reason="cumulative_limit", challenge=challenge, remaining_attempts=0)

    matched = verify_otp_digest(
        otp=cleaned_otp,
        challenge_id=challenge.challenge_id,
        user_id=challenge.user_id,
        purpose=challenge.purpose,
        expected_hash=challenge.otp_hash,
        secret=hmac_secret,
        key_version=challenge.key_version,
    )
    if not matched:
        challenge.attempts = int(challenge.attempts or 0) + 1
        challenge.updated_at = now
        remaining = max(0, int(challenge.max_attempts) - challenge.attempts)
        reason = "invalid_code"
        if remaining == 0:
            challenge.invalidated_at = now
            challenge.invalidation_reason = "max_attempts_exceeded"
            reason = "max_attempts"
        # Commit failed attempt increment immediately so HTTP error never rolls it back!
        db.commit()
        return OTPVerifyResult(ok=False, reason=reason, challenge=challenge, remaining_attempts=remaining)

    # UserAccount was already locked in canonical order at the top of verify_otp_challenge
    user = locked_user

    # Atomically consume the challenge (guards single-use on both PostgreSQL & SQLite)
    consumed_rows = (
        db.query(EmailOTPChallenge)
        .filter(
            EmailOTPChallenge.challenge_id == challenge.challenge_id,
            EmailOTPChallenge.used_at.is_(None),
            EmailOTPChallenge.invalidated_at.is_(None),
        )
        .update({EmailOTPChallenge.used_at: now, EmailOTPChallenge.updated_at: now}, synchronize_session="fetch")
    )
    if consumed_rows != 1:
        db.rollback()
        return OTPVerifyResult(ok=False, reason="already_used", challenge=challenge, remaining_attempts=0)
    if challenge.delivery_id:
        outbox = db.get(EmailDeliveryOutbox, challenge.delivery_id)
        if outbox is not None:
            if outbox.status == "pending":
                outbox.status = "expired"
                outbox.next_retry_at = None
            purge_outbox_payload(outbox, now=now)

    reset_token: str | None = None
    reset_ttl: int | None = None

    if expected_purpose == OTP_PURPOSE_SIGNUP:
        user.email_verified = True
        user.email_verified_at = now
        _invalidate_active_challenges(
            db,
            user_id=user.user_id,
            purpose=OTP_PURPOSE_SIGNUP,
            reason="account_verified",
            now=now,
            exclude_challenge_id=challenge.challenge_id,
        )
        _invalidate_legacy_verification_tokens(db, user_id=user.user_id, now=now)
    elif expected_purpose == OTP_PURPOSE_PASSWORD_RESET:
        # Invalidate any prior unused reset authorizations for this user before issuing a new one
        (
            db.query(PasswordResetAuthorization)
            .filter(
                PasswordResetAuthorization.user_id == user.user_id,
                PasswordResetAuthorization.used_at.is_(None),
            )
            .update({PasswordResetAuthorization.used_at: now}, synchronize_session=False)
        )
        reset_ttl = max(120, int(c.password_reset_token_ttl_seconds))
        reset_token = secrets.token_urlsafe(32)
        reset_auth = PasswordResetAuthorization(
            reset_token_id=f"rst_{uuid.uuid4().hex[:14]}",
            user_id=user.user_id,
            challenge_id=challenge.challenge_id,
            token_hash=hashlib.sha256(reset_token.encode("utf-8")).hexdigest(),
            created_at=now,
            expires_at=now + timedelta(seconds=reset_ttl),
        )
        db.add(reset_auth)
        _invalidate_active_challenges(
            db,
            user_id=user.user_id,
            purpose=OTP_PURPOSE_PASSWORD_RESET,
            reason="reset_otp_verified",
            now=now,
            exclude_challenge_id=challenge.challenge_id,
        )

    db.commit()
    db.refresh(user)
    db.refresh(challenge)
    return OTPVerifyResult(
        ok=True,
        reason="verified",
        user=user,
        challenge=challenge,
        remaining_attempts=max(0, int(challenge.max_attempts) - int(challenge.attempts)),
        reset_token=reset_token,
        reset_expires_in=reset_ttl,
    )


def consume_password_reset_authorization(
    db: Session,
    *,
    raw_reset_token: str,
    new_password_hash: str,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
    dispatch_confirmation_immediately: bool = True,
) -> tuple[UserAccount | None, str]:
    """Consume a single-use password-reset authorization, update password, and revoke all sessions."""
    cleaned = (raw_reset_token or "").strip()
    if len(cleaned) < 20:
        return None, "invalid"
    token_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
    now = _utcnow()

    # Canonical lock order (UserAccount -> PasswordResetAuthorization) prevents AB-BA deadlocks
    # with verify_otp_challenge on PostgreSQL.
    target_user_id = (
        db.query(PasswordResetAuthorization.user_id)
        .filter(PasswordResetAuthorization.token_hash == token_hash)
        .scalar()
    )
    if not target_user_id:
        return None, "invalid"

    user_q = db.query(UserAccount).filter(UserAccount.user_id == target_user_id)
    if _is_pg(db):
        user_q = user_q.with_for_update()
    user = user_q.first()
    if user is None or not user.is_active:
        db.rollback()
        return None, "invalid"

    q = db.query(PasswordResetAuthorization).filter(PasswordResetAuthorization.token_hash == token_hash)
    if _is_pg(db):
        q = q.with_for_update()
    auth_row = q.first()
    if auth_row is None:
        db.rollback()
        return None, "invalid"
    if auth_row.used_at is not None:
        db.rollback()
        return None, "already_used"
    if _as_utc(auth_row.expires_at) <= now:
        db.rollback()
        return None, "expired"

    # Atomic single-use consume (guards both PostgreSQL & SQLite) + invalidate any other reset tokens
    consumed = (
        db.query(PasswordResetAuthorization)
        .filter(
            PasswordResetAuthorization.reset_token_id == auth_row.reset_token_id,
            PasswordResetAuthorization.used_at.is_(None),
        )
        .update({PasswordResetAuthorization.used_at: now}, synchronize_session="fetch")
    )
    if consumed != 1:
        db.rollback()
        return None, "already_used"
    (
        db.query(PasswordResetAuthorization)
        .filter(
            PasswordResetAuthorization.user_id == user.user_id,
            PasswordResetAuthorization.used_at.is_(None),
        )
        .update({PasswordResetAuthorization.used_at: now}, synchronize_session=False)
    )
    user.password_hash = new_password_hash
    # Revoke all existing sessions for this user immediately upon password change
    (
        db.query(UserSession)
        .filter(UserSession.user_id == user.user_id, UserSession.revoked_at.is_(None))
        .update({UserSession.revoked_at: now}, synchronize_session=False)
    )
    db.commit()
    db.refresh(user)

    # Best-effort confirmation email (non-sensitive)
    try:
        c = cfg or default_settings
        app_url = (c.app_public_url or "https://app.codedna.in").strip().rstrip("/")
        rendered = render_password_reset_confirmed_email(display_name=user.display_name, app_url=app_url)
        delivery, _ = enqueue_email_delivery(
            db,
            user_id=user.user_id,
            recipient_email=user.email,
            rendered=rendered,
            idempotency_key=f"codedna-pwreset-done-{auth_row.reset_token_id}",
            is_sensitive=False,
            cfg=c,
        )
        if not dispatch_confirmation_immediately:
            delivery.claimed_by = "bg-pwreset-confirm"
            delivery.claim_expires_at = _utcnow() + timedelta(seconds=45)
        db.commit()
        if dispatch_confirmation_immediately:
            dispatch_single_email(db, delivery, cfg=c, http_client=http_client)
            db.commit()
    except Exception:
        db.rollback()

    return user, "reset"


def send_signup_verified_confirmation(
    db: Session,
    *,
    user: UserAccount,
    cfg: Settings | None = None,
    http_client: httpx.Client | None = None,
    dispatch_immediately: bool = True,
) -> str | None:
    """Enqueue and optionally send non-sensitive verification confirmation email.

    Returns `delivery_id` when enqueued (or `None` if skipped/quota-exhausted).
    """
    try:
        c = cfg or default_settings
        app_url = (c.app_public_url or "https://app.codedna.in").strip().rstrip("/")
        rendered = render_verification_confirmed_email(display_name=user.display_name, app_url=app_url)
        delivery, _ = enqueue_email_delivery(
            db,
            user_id=user.user_id,
            recipient_email=user.email,
            rendered=rendered,
            idempotency_key=f"codedna-verified-{user.user_id}",
            is_sensitive=False,
            cfg=c,
        )
        if not dispatch_immediately:
            delivery.claimed_by = "bg-confirm-dispatch"
            delivery.claim_expires_at = _utcnow() + timedelta(seconds=45)
        db.commit()
        if dispatch_immediately:
            dispatch_single_email(db, delivery, cfg=c, http_client=http_client)
            db.commit()
        return delivery.delivery_id
    except Exception:
        db.rollback()
        return None
