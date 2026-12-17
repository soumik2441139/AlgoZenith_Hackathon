"""Server-side authentication, session management, CSRF checks, and rate limiting."""

from __future__ import annotations

import hashlib
import ipaddress
import secrets
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import bcrypt
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.config.settings import settings
from database.db import get_db
from database.models import Profile, UsageQuotaRecord, UserAccount, UserSession

AUTH_COOKIE_NAME = "codedna_session"
ANON_COOKIE_NAME = "codedna_anon_session"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def hash_password(password: str) -> str:
    """Hash a user password using bcrypt (12 rounds)."""
    pw_bytes = password.encode("utf-8")
    if len(pw_bytes) > 72:
        raise ValueError("Password must be at most 72 UTF-8 bytes.")
    return bcrypt.hashpw(pw_bytes, bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a password against its stored bcrypt hash in constant time."""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def hash_session_token(raw_token: str) -> str:
    """Store only SHA-256 hashes of high-entropy opaque session tokens."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ActorIdentity:
    profile_id: str
    is_authenticated: bool
    is_anonymous: bool
    user_id: str | None = None
    email: str | None = None
    display_name: str | None = None
    session_id: str | None = None


def ensure_profile(db: Session, profile_id: str, display_name: str) -> Profile:
    """Ensure a Profile row exists so FK constraints always hold."""
    profile = db.get(Profile, profile_id)
    if profile is None:
        profile = Profile(
            profile_id=profile_id,
            display_name=display_name[:120],
            preferences={
                "ai_analysis_enabled": True,
                "mistake_prioritization_enabled": True,
                "minimization_enabled": True,
                "default_test_count": 15,
            },
        )
        db.add(profile)
        db.flush()
    return profile


def create_server_session(
    db: Session,
    *,
    profile_id: str,
    user_id: str | None,
    is_anonymous: bool,
    ttl_hours: int,
) -> tuple[UserSession, str]:
    """Create a persisted server-side session and return (record, raw_opaque_token)."""
    raw_token = secrets.token_urlsafe(32)
    now = _utcnow()
    rec = UserSession(
        session_id=f"us_{uuid.uuid4().hex[:12]}",
        token_hash=hash_session_token(raw_token),
        user_id=user_id,
        profile_id=profile_id,
        is_anonymous=is_anonymous,
        expires_at=now + timedelta(hours=ttl_hours),
        revoked_at=None,
        created_at=now,
    )
    db.add(rec)
    db.commit()
    return rec, raw_token


def set_session_cookie(response: Response, *, name: str, raw_token: str, max_age_seconds: int) -> None:
    response.set_cookie(
        key=name,
        value=raw_token,
        max_age=max_age_seconds,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def clear_session_cookie(response: Response, name: str) -> None:
    response.delete_cookie(key=name, path="/", samesite="lax", httponly=True, secure=settings.cookie_secure)


def _expired_cookie_headers(name: str) -> dict[str, str]:
    """Build a Set-Cookie header that clears `name` even when raising HTTPException."""
    secure_attr = "; Secure" if settings.cookie_secure else ""
    return {
        "Set-Cookie": f"{name}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{secure_attr}",
    }


def _lookup_valid_session(db: Session, raw_token: str | None, *, expect_anonymous: bool) -> UserSession | None:
    if not raw_token or len(raw_token) < 16:
        return None
    token_hash = hash_session_token(raw_token)
    rec = db.query(UserSession).filter(UserSession.token_hash == token_hash).first()
    if rec is None:
        return None
    if rec.is_anonymous != expect_anonymous:
        return None
    if rec.revoked_at is not None:
        return None
    if _as_utc(rec.expires_at) <= _utcnow():
        return None
    return rec


def anonymous_demo_permitted() -> bool:
    """Anonymous demo access is only possible when explicitly enabled AND not in a secure (production) deployment."""
    return bool(settings.allow_anonymous_demo) and not bool(settings.cookie_secure)


def resolve_actor(
    request: Request,
    response: Response,
    db: Session,
    *,
    create_anon_if_missing: bool = True,
) -> ActorIdentity:
    """Resolve the current actor strictly from server-verified HttpOnly cookies.

    Client-supplied headers such as X-Profile-ID are NEVER trusted for authorization.
    Authenticated users and anonymous demo sessions are strictly isolated, and
    historical shared submissions under DEFAULT_PROFILE_ID are never assigned to them.
    """
    auth_token = request.cookies.get(AUTH_COOKIE_NAME)
    if auth_token:
        rec = _lookup_valid_session(db, auth_token, expect_anonymous=False)
        if rec is None:
            clear_session_cookie(response, AUTH_COOKIE_NAME)
            raise HTTPException(
                status_code=401,
                detail={"code": "INVALID_OR_EXPIRED_SESSION", "message": "Authentication session is invalid or expired."},
                headers=_expired_cookie_headers(AUTH_COOKIE_NAME),
            )
        user = db.get(UserAccount, rec.user_id) if rec.user_id else None
        if user is None or not user.is_active:
            clear_session_cookie(response, AUTH_COOKIE_NAME)
            raise HTTPException(
                status_code=401,
                detail={"code": "ACCOUNT_INACTIVE", "message": "Account is unavailable."},
                headers=_expired_cookie_headers(AUTH_COOKIE_NAME),
            )
        if settings.email_verification_required and not user.email_verified:
            clear_session_cookie(response, AUTH_COOKIE_NAME)
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "EMAIL_NOT_VERIFIED",
                    "message": "Verify your email address before accessing CodeDNA.",
                },
                headers=_expired_cookie_headers(AUTH_COOKIE_NAME),
            )
        return ActorIdentity(
            profile_id=user.profile_id,
            is_authenticated=True,
            is_anonymous=False,
            user_id=user.user_id,
            email=user.email,
            display_name=user.display_name,
            session_id=rec.session_id,
        )

    if not anonymous_demo_permitted():
        raise HTTPException(
            status_code=401,
            detail={"code": "AUTH_REQUIRED", "message": "Sign in to access CodeDNA."},
            headers={"Cache-Control": "no-store"},
        )

    anon_token = request.cookies.get(ANON_COOKIE_NAME)
    if anon_token:
        anon_rec = _lookup_valid_session(db, anon_token, expect_anonymous=True)
        if anon_rec is not None:
            return ActorIdentity(
                profile_id=anon_rec.profile_id,
                is_authenticated=False,
                is_anonymous=True,
                display_name="Anonymous Demo Session",
                session_id=anon_rec.session_id,
            )
        clear_session_cookie(response, ANON_COOKIE_NAME)

    if not create_anon_if_missing:
        return ActorIdentity(
            profile_id=f"anon_ephemeral_{uuid.uuid4().hex[:10]}",
            is_authenticated=False,
            is_anonymous=True,
            display_name="Anonymous Demo Session",
        )

    # Issue a brand-new server-owned anonymous profile + HttpOnly cookie
    anon_profile_id = f"anon_{uuid.uuid4().hex[:12]}"
    ensure_profile(db, anon_profile_id, "Anonymous Demo Visitor")
    anon_rec, raw_anon = create_server_session(
        db,
        profile_id=anon_profile_id,
        user_id=None,
        is_anonymous=True,
        ttl_hours=settings.anon_session_ttl_hours,
    )
    set_session_cookie(
        response,
        name=ANON_COOKIE_NAME,
        raw_token=raw_anon,
        max_age_seconds=settings.anon_session_ttl_hours * 3600,
    )
    return ActorIdentity(
        profile_id=anon_profile_id,
        is_authenticated=False,
        is_anonymous=True,
        display_name="Anonymous Demo Session",
        session_id=anon_rec.session_id,
    )


def verify_csrf_origin(request: Request) -> None:
    """Reject cross-site state-changing requests when Origin/Referer does not match allowed origins."""
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    candidate = origin or referer
    if not candidate:
        if settings.cookie_secure and request.cookies.get(AUTH_COOKIE_NAME):
            raise HTTPException(
                status_code=403,
                detail={"code": "CSRF_ORIGIN_REQUIRED", "message": "Request origin is required."},
            )
        return
    parsed = urlparse(candidate)
    if not parsed.scheme or not parsed.netloc:
        raise HTTPException(status_code=403, detail={"code": "CSRF_ORIGIN_INVALID", "message": "Invalid request origin."})
    normalized = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    allowed = {o.rstrip("/") for o in settings.cors_origins}
    # Also permit same-host requests (e.g., behind Nginx reverse proxy)
    host_header = (request.headers.get("host") or "").strip()
    if host_header:
        allowed.add(f"http://{host_header}")
        allowed.add(f"https://{host_header}")
    if normalized not in allowed:
        raise HTTPException(
            status_code=403,
            detail={"code": "CSRF_ORIGIN_MISMATCH", "message": "Cross-origin state-changing request rejected."},
        )


class SlidingWindowRateLimiter:
    """Lightweight in-memory sliding-window rate limiter keyed by (bucket, client_ip)."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def reset(self) -> None:
        self._hits.clear()

    def check(
        self,
        request: Request,
        *,
        bucket: str,
        limit: int,
        window_seconds: int = 60,
        key_override: str | None = None,
    ) -> None:
        if not settings.rate_limit_enabled:
            return
        if key_override is not None:
            client_ip = key_override
        else:
            peer = request.client.host if request.client else "unknown"
            # Trust X-Real-IP only when received from genuine loopback or RFC1918/private reverse proxies
            is_trusted_proxy = False
            try:
                ip_obj = ipaddress.ip_address(peer)
                is_trusted_proxy = ip_obj.is_loopback or ip_obj.is_private
            except ValueError:
                is_trusted_proxy = False
            real_ip = (request.headers.get("x-real-ip") or "").strip() if is_trusted_proxy else ""
            client_ip = real_ip or peer

        now = time.monotonic()
        cutoff = now - window_seconds
        dq = self._hits[(bucket, client_ip)]
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= limit:
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "RATE_LIMIT_EXCEEDED",
                    "message": f"Too many requests for '{bucket}'. Please wait before retrying.",
                },
            )
        dq.append(now)

        # Periodically prune expired keys to keep memory bounded
        if len(self._hits) > 2048:
            expired_keys = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
            for k in expired_keys:
                self._hits.pop(k, None)


def resolve_client_ip(request: Request) -> str:
    """Resolve client IP, trusting X-Real-IP only from loopback or RFC1918/private reverse proxies."""
    peer = request.client.host if request.client else "unknown"
    is_trusted_proxy = False
    try:
        ip_obj = ipaddress.ip_address(peer)
        is_trusted_proxy = ip_obj.is_loopback or ip_obj.is_private
    except ValueError:
        is_trusted_proxy = False
    real_ip = (request.headers.get("x-real-ip") or "").strip() if is_trusted_proxy else ""
    return real_ip or peer


def reserve_persistent_quota(
    db: Session,
    *,
    bucket: str,
    scope_key: str,
    limit: int,
) -> None:
    """Atomically reserve one unit of a daily DB-persisted quota BEFORE executing expensive work.

    Survives restarts and prevents concurrent requests from racing past `limit`.
    """
    if not settings.rate_limit_enabled:
        return
    day = _utcnow().strftime("%Y-%m-%d")
    now = _utcnow()
    # Ensure row exists (safe under concurrent first-hit via try/rollback)
    existing = db.get(UsageQuotaRecord, (day, bucket, scope_key))
    if existing is None:
        try:
            db.add(UsageQuotaRecord(day_utc=day, bucket=bucket, scope_key=scope_key, count=0, updated_at=now))
            db.commit()
        except Exception:
            db.rollback()

    # Atomic conditional increment: succeeds ONLY if count < limit
    res = db.execute(
        text(
            "UPDATE usage_quotas SET count = count + 1, updated_at = :now "
            "WHERE day_utc = :day AND bucket = :bucket AND scope_key = :scope AND count < :lim"
        ),
        {"now": now, "day": day, "bucket": bucket, "scope": scope_key, "lim": limit},
    )
    db.commit()
    if res.rowcount == 0:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "DAILY_QUOTA_EXCEEDED",
                "message": f"Daily quota exceeded for '{bucket}' (limit: {limit}/day).",
            },
        )


rate_limiter = SlidingWindowRateLimiter()


def require_verified_user(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> ActorIdentity:
    """Default-deny FastAPI dependency for every protected product endpoint.

    Validates the server-side session (cookie -> hashed token -> unexpired, unrevoked session ->
    active account -> verified email) and returns the authoritative identity derived ONLY from the
    server session (never from request bodies/headers). Anonymous demo actors are accepted ONLY when
    ALLOW_ANONYMOUS_DEMO=true AND COOKIE_SECURE=false (isolated local dev/CI); in any secure/production
    deployment protected resources, jobs, AI and execution are unreachable anonymously. Fails closed.
    """
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    anonymous_ok = anonymous_demo_permitted() and actor.is_anonymous
    if not (actor.is_authenticated and actor.user_id) and not anonymous_ok:
        raise HTTPException(
            status_code=401,
            detail={"code": "AUTH_REQUIRED", "message": "Sign in to access CodeDNA."},
            headers={"Cache-Control": "no-store"},
        )
    return actor
