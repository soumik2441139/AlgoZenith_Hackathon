"""Comprehensive unit, integration, security, concurrency, and migration tests
for CodeDNA Email OTP Verification (P0 Signup OTP + P1 Password Recovery).

All external Resend HTTP calls are intercepted via `httpx.MockTransport` — zero real
emails are sent during automated test runs.
"""

from __future__ import annotations

import base64
import concurrent.futures
import os
import re
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.auth.security import (
    AUTH_COOKIE_NAME,
    create_server_session,
    hash_password,
    rate_limiter,
    verify_password,
)
from backend.app.config.settings import Settings, settings as global_settings
from backend.app.email.crypto import (
    OutboxCryptoConfigError,
    OutboxDecryptionError,
    build_outbox_aad,
    decrypt_outbox_payload,
    encrypt_outbox_payload,
    validate_otp_production_secrets,
)
from backend.app.email.otp_service import (
    OTP_PURPOSE_PASSWORD_RESET,
    OTP_PURPOSE_SIGNUP,
    OTPIssueError,
    consume_password_reset_authorization,
    generate_otp,
    hash_otp,
    issue_otp_challenge,
    mask_email,
    verify_otp_challenge,
    verify_otp_digest,
)
from backend.app.email.resend_service import (
    claim_pending_email_deliveries,
    dispatch_single_email,
    enqueue_and_try_send_verification,
    flush_email_outbox,
    verify_email_token,
)
from backend.app.main import app, get_db
from backend.app.security.monitoring import scrub_sentry_event
from database.db import init_db
from database.models import (
    EmailDeliveryOutbox,
    EmailOTPChallenge,
    EmailVerificationToken,
    Profile,
    UserAccount,
)

TEST_HMAC_SECRET = "a" * 64  # 32 bytes hex
TEST_OUTBOX_KEY = "b" * 64   # 32 bytes hex (distinct)


def _make_cfg(**overrides) -> Settings:
    defaults = dict(
        email_verification_required=True,
        email_verification_method="otp",
        email_otp_hmac_secret=TEST_HMAC_SECRET,
        email_otp_hmac_key_version="v1",
        email_outbox_encryption_key=TEST_OUTBOX_KEY,
        email_outbox_encryption_key_version="v1",
        email_otp_ttl_seconds=300,
        email_otp_max_attempts=5,
        email_otp_cumulative_max_attempts_window=12,
        email_otp_resend_cooldown_seconds=60,
        email_otp_resend_limit=3,
        email_otp_resend_window_seconds=900,
        email_otp_daily_user_limit=10,
        email_global_daily_limit=90,
        password_reset_token_ttl_seconds=600,
        resend_api_key="re_test_key_only",
        resend_from_email="CodeDNA <verify@mail.codedna.in>",
        app_public_url="https://app.codedna.in",
        cors_origins=["https://app.codedna.in", "http://testserver"],
        cookie_secure=False,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _make_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    init_db(engine, seed=False)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def _seed_user(db, *, email: str = "dev@example.com", verified: bool = False, password: str = "StrongPass!123") -> UserAccount:
    uid = f"usr_{uuid.uuid4().hex[:10]}"
    pid = f"prof_{uuid.uuid4().hex[:10]}"
    db.add(Profile(profile_id=pid, display_name="Test Dev", preferences={}))
    user = UserAccount(
        user_id=uid,
        profile_id=pid,
        email=email,
        display_name="Test Dev",
        password_hash=hash_password(password),
        is_active=True,
        email_verified=verified,
        email_verified_at=datetime.now(timezone.utc) if verified else None,
    )
    db.add(user)
    db.commit()
    return user


def _mock_resend_client(*, status_code: int = 200, captured: list[dict] | None = None) -> httpx.Client:
    def _handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            import json

            captured.append(
                {
                    "url": str(request.url),
                    "headers": dict(request.headers),
                    "json": json.loads(request.content.decode("utf-8")),
                }
            )
        if status_code == 200:
            return httpx.Response(200, json={"id": f"re_msg_{uuid.uuid4().hex[:8]}"})
        return httpx.Response(status_code, text="upstream error")

    return httpx.Client(transport=httpx.MockTransport(_handler))


def _extract_otp_from_captured(captured_entry: dict) -> str:
    text_body = captured_entry["json"]["text"]
    m = re.search(r"\b(\d{6})\b", text_body)
    assert m is not None, f"Could not find 6-digit OTP in email text: {text_body!r}"
    return m.group(1)


# =============================================================================
# 1. UNIT TESTS — CSPRNG, HMAC, AES-256-GCM, Secret Validation, Masking, Sentry
# =============================================================================


def test_otp_generation_format_and_leading_zeros():
    samples = [generate_otp() for _ in range(500)]
    assert all(len(c) == 6 and c.isdigit() for c in samples)
    with patch("backend.app.email.otp_service.secrets.randbelow", return_value=42):
        assert generate_otp() == "000042"
    with patch("backend.app.email.otp_service.secrets.randbelow", return_value=0):
        assert generate_otp() == "000000"


def test_otp_hmac_binding_and_constant_time_verify():
    secret = bytes.fromhex(TEST_HMAC_SECRET)
    digest = hash_otp(
        otp="042918",
        challenge_id="otp_1",
        user_id="usr_1",
        purpose=OTP_PURPOSE_SIGNUP,
        secret=secret,
        key_version="v1",
    )
    assert len(digest) == 64
    assert verify_otp_digest(
        otp="042918",
        expected_hash=digest,
        challenge_id="otp_1",
        user_id="usr_1",
        purpose=OTP_PURPOSE_SIGNUP,
        secret=secret,
        key_version="v1",
    )
    # Wrong OTP, wrong purpose, wrong user, wrong challenge, wrong key_version all fail
    assert not verify_otp_digest(
        otp="042919", expected_hash=digest, challenge_id="otp_1", user_id="usr_1", purpose=OTP_PURPOSE_SIGNUP, secret=secret
    )
    assert not verify_otp_digest(
        otp="042918", expected_hash=digest, challenge_id="otp_1", user_id="usr_1", purpose=OTP_PURPOSE_PASSWORD_RESET, secret=secret
    )
    assert not verify_otp_digest(
        otp="042918", expected_hash=digest, challenge_id="otp_1", user_id="usr_2", purpose=OTP_PURPOSE_SIGNUP, secret=secret
    )
    assert not verify_otp_digest(
        otp="042918", expected_hash=digest, challenge_id="otp_2", user_id="usr_1", purpose=OTP_PURPOSE_SIGNUP, secret=secret
    )
    assert not verify_otp_digest(
        otp="042918", expected_hash=digest, challenge_id="otp_1", user_id="usr_1", purpose=OTP_PURPOSE_SIGNUP, secret=secret, key_version="v2"
    )


def test_aes_256_gcm_outbox_encryption_decryption_aad_tamper_and_wrong_key():
    key = bytes.fromhex(TEST_OUTBOX_KEY)
    aad = build_outbox_aad(
        delivery_id="eml_123",
        idempotency_key="otp:signup:1",
        template_name="signup_otp",
        recipient_email="dev@example.com",
    )
    env1 = encrypt_outbox_payload(html_body="<p>004291</p>", text_body="Code: 004291", aad=aad, key=key)
    env2 = encrypt_outbox_payload(html_body="<p>004291</p>", text_body="Code: 004291", aad=aad, key=key)
    # Unique 12-byte nonce ensures different ciphertexts for identical plaintexts
    assert env1 != env2
    assert "004291" not in env1

    html, text = decrypt_outbox_payload(envelope=env1, aad=aad, key=key)
    assert html == "<p>004291</p>"
    assert text == "Code: 004291"

    # Tampered AAD fails authentication tag check
    bad_aad = build_outbox_aad(
        delivery_id="eml_999",
        idempotency_key="otp:signup:1",
        template_name="signup_otp",
        recipient_email="dev@example.com",
    )
    with pytest.raises(OutboxDecryptionError):
        decrypt_outbox_payload(envelope=env1, aad=bad_aad, key=key)

    # Wrong key fails
    with pytest.raises(OutboxDecryptionError):
        decrypt_outbox_payload(envelope=env1, aad=aad, key=bytes.fromhex(TEST_HMAC_SECRET))

    # Tampered ciphertext fails (envelope format: key_version:b64_nonce:b64_ct)
    version, b64_nonce, b64_ct = env1.split(":", 2)
    raw = bytearray(base64.urlsafe_b64decode(b64_ct))
    raw[0] ^= 0xFF
    tampered = f"{version}:{b64_nonce}:{base64.urlsafe_b64encode(bytes(raw)).decode('ascii')}"
    with pytest.raises(OutboxDecryptionError):
        decrypt_outbox_payload(envelope=tampered, aad=aad, key=key)


def test_secret_validation_fails_closed_on_missing_weak_or_identical_secrets():
    with pytest.raises(OutboxCryptoConfigError):
        validate_otp_production_secrets(_make_cfg(email_otp_hmac_secret=""))
    with pytest.raises(OutboxCryptoConfigError):
        validate_otp_production_secrets(_make_cfg(email_otp_hmac_secret="short"))
    with pytest.raises(OutboxCryptoConfigError):
        validate_otp_production_secrets(_make_cfg(email_outbox_encryption_key=""))
    with pytest.raises(OutboxCryptoConfigError):
        validate_otp_production_secrets(
            _make_cfg(email_otp_hmac_secret=TEST_HMAC_SECRET, email_outbox_encryption_key=TEST_HMAC_SECRET)
        )
    # Valid distinct 32-byte secrets succeed
    validate_otp_production_secrets(_make_cfg())


def test_mask_email_preserves_privacy():
    assert mask_email("alice.smith@codedna.in") == "al***@codedna.in"
    assert mask_email("ab@codedna.in") == "a*@codedna.in"
    assert mask_email("a@codedna.in") == "*@codedna.in"


def test_sentry_scrubs_otp_reset_token_and_encryption_secrets():
    event = {
        "extra": {
            "otp": "123456",
            "otp_code": "654321",
            "otp_hash": "deadbeef",
            "reset_token": "rst_secret",
            "new_password": "Password123!",
            "email_otp_hmac_secret": TEST_HMAC_SECRET,
            "email_outbox_encryption_key": TEST_OUTBOX_KEY,
            "encrypted_payload": "v1:abc:def",
            "html_body": "<p>secret</p>",
            "text_body": "secret",
            "challenge_id": "otp_safe_id",
        }
    }
    cleaned = scrub_sentry_event(event)
    for key in (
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
    ):
        assert cleaned["extra"][key] == "[REDACTED]"
    assert cleaned["extra"]["challenge_id"] == "otp_safe_id"

    # Also verify stacktrace frame locals (`vars`) and substring keys (raw_otp, html, text) are stripped
    exc_event = {
        "exception": {
            "values": [
                {
                    "stacktrace": {
                        "frames": [
                            {
                                "filename": "otp_service.py",
                                "vars": {"raw_otp": "004291", "hmac_secret": "supersecret"},
                            }
                        ]
                    }
                }
            ]
        },
        "extra": {"raw_otp": "004291", "html": "<p>004291</p>", "text": "004291"},
    }
    cleaned_exc = scrub_sentry_event(exc_event)
    assert "vars" not in cleaned_exc["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert cleaned_exc["extra"]["raw_otp"] == "[REDACTED]"
    assert cleaned_exc["extra"]["html"] == "[REDACTED]"
    assert cleaned_exc["extra"]["text"] == "[REDACTED]"


# =============================================================================
# 2. SERVICE INTEGRATION & SECURITY TESTS
# =============================================================================


def test_signup_otp_end_to_end_encrypted_outbox_and_post_send_purge():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg()
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="newdev@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            result = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)

        assert result.dispatched_now is True
        assert len(captured) == 1
        raw_otp = _extract_otp_from_captured(captured[0])

        # Verify DB never stores plaintext OTP or plaintext body, and encrypted_payload is purged post-2xx
        challenge = db.get(EmailOTPChallenge, result.challenge.challenge_id)
        assert challenge is not None
        assert raw_otp not in challenge.otp_hash
        outbox = db.query(EmailDeliveryOutbox).filter(EmailDeliveryOutbox.user_id == user.user_id).one()
        assert outbox.is_sensitive is True
        assert outbox.html_body == ""
        assert outbox.text_body == ""
        assert outbox.encrypted_payload is None
        assert outbox.payload_purged_at is not None

        # Verify valid OTP activates account
        v = verify_otp_challenge(
            db,
            challenge_id=result.challenge.challenge_id,
            otp=raw_otp,
            expected_purpose=OTP_PURPOSE_SIGNUP,
            cfg=cfg,
        )
        assert v.ok is True
        assert v.reason == "verified"
        assert v.user is not None and v.user.email_verified is True
        assert v.user.email_verified_at is not None


def test_wrong_otp_increments_attempts_and_locks_out_at_five():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg(email_otp_max_attempts=5)
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="brute@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            res = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        cid = res.challenge.challenge_id
        real_otp = _extract_otp_from_captured(captured[0])
        wrong_otp = "000000" if real_otp != "000000" else "999999"

        for expected_attempt in range(1, 5):
            vr = verify_otp_challenge(db, challenge_id=cid, otp=wrong_otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
            assert vr.ok is False
            assert vr.reason == "invalid_code"
            ch = db.get(EmailOTPChallenge, cid)
            assert ch.attempts == expected_attempt
            assert ch.invalidated_at is None

        # 5th wrong attempt triggers max_attempts lockout and invalidates challenge
        vr5 = verify_otp_challenge(db, challenge_id=cid, otp=wrong_otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert vr5.ok is False
        assert vr5.reason == "max_attempts"

        # Even submitting the real OTP afterward is rejected
        vr_after = verify_otp_challenge(db, challenge_id=cid, otp=real_otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert vr_after.ok is False
        assert vr_after.reason in ("invalidated", "max_attempts", "not_found")


def test_cumulative_attempt_cap_blocks_across_resends():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg(
        email_otp_max_attempts=3,
        email_otp_cumulative_max_attempts_window=4,
        email_otp_resend_cooldown_seconds=0,
        email_otp_resend_limit=10,
    )
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="cumul@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            r1 = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        real1 = _extract_otp_from_captured(captured[-1])
        wrong1 = "111111" if real1 != "111111" else "222222"

        # Burn 3 attempts on challenge 1 (locks out challenge 1)
        for _ in range(3):
            vr = verify_otp_challenge(db, challenge_id=r1.challenge.challenge_id, otp=wrong1, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
            assert vr.ok is False

        # Issue challenge 2 (cooldown=0 for test)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            r2 = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        real2 = _extract_otp_from_captured(captured[-1])
        wrong2 = "333333" if real2 != "333333" else "444444"

        # 1 more wrong attempt reaches cumulative cap of 4
        vr4 = verify_otp_challenge(db, challenge_id=r2.challenge.challenge_id, otp=wrong2, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert vr4.ok is False

        # Next attempt (even with valid real2) is blocked by cumulative attempt cap!
        vr_blocked = verify_otp_challenge(db, challenge_id=r2.challenge.challenge_id, otp=real2, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert vr_blocked.ok is False
        assert vr_blocked.reason == "cumulative_limit"


def test_expired_otp_rejected_and_expired_outbox_never_dispatched():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg(email_otp_ttl_seconds=300)
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="expired@example.com", verified=False)
        # Simulate Resend outage on first send so encrypted outbox stays pending
        with _mock_resend_client(status_code=503, captured=captured) as client:
            res = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        assert res.dispatched_now is False

        # Fast-forward expiry on both challenge and outbox
        past = datetime.now(timezone.utc) - timedelta(seconds=10)
        ch = db.get(EmailOTPChallenge, res.challenge.challenge_id)
        outbox = db.query(EmailDeliveryOutbox).filter(EmailDeliveryOutbox.user_id == user.user_id).one()
        ch.expires_at = past
        outbox.expires_at = past
        outbox.next_retry_at = past
        db.commit()

        # Verify expired OTP rejected
        vr = verify_otp_challenge(db, challenge_id=ch.challenge_id, otp="123456", expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert vr.ok is False
        assert vr.reason == "expired"

        # Verify reconciler refuses to dispatch expired outbox & purges encrypted payload
        captured_after: list[dict] = []
        with _mock_resend_client(status_code=200, captured=captured_after) as client:
            sent = dispatch_single_email(db, outbox, cfg=cfg, http_client=client)
            db.commit()
        assert sent is False
        assert len(captured_after) == 0
        db.refresh(outbox)
        assert outbox.status == "expired"
        assert outbox.encrypted_payload is None
        assert outbox.payload_purged_at is not None


def test_replay_after_successful_verification_rejected():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg()
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="replay@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            res = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        raw_otp = _extract_otp_from_captured(captured[0])

        vr1 = verify_otp_challenge(db, challenge_id=res.challenge.challenge_id, otp=raw_otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert vr1.ok is True
        vr2 = verify_otp_challenge(db, challenge_id=res.challenge.challenge_id, otp=raw_otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert vr2.ok is False
        assert vr2.reason == "already_used"


def test_resend_invalidates_prior_challenge_and_purges_prior_pending_outbox():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg(email_otp_resend_cooldown_seconds=0)
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="resend@example.com", verified=False)
        # First send fails (stays queued/encrypted)
        with _mock_resend_client(status_code=503, captured=captured) as client:
            r1 = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        otp1 = _extract_otp_from_captured(captured[-1])

        outbox1 = db.query(EmailDeliveryOutbox).filter(EmailDeliveryOutbox.user_id == user.user_id).one()
        assert outbox1.encrypted_payload is not None

        # Resend succeeds — must invalidate challenge 1 AND purge outbox 1
        with _mock_resend_client(status_code=200, captured=captured) as client:
            r2 = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        otp2 = _extract_otp_from_captured(captured[-1])

        ch1 = db.get(EmailOTPChallenge, r1.challenge.challenge_id)
        db.refresh(outbox1)
        assert ch1.invalidated_at is not None
        assert outbox1.status == "expired"
        assert outbox1.encrypted_payload is None

        # Old OTP is rejected; new OTP succeeds
        vr_old = verify_otp_challenge(db, challenge_id=r1.challenge.challenge_id, otp=otp1, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert vr_old.ok is False
        vr_new = verify_otp_challenge(db, challenge_id=r2.challenge.challenge_id, otp=otp2, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert vr_new.ok is True
        assert vr_new.challenge.challenge_id == r2.challenge.challenge_id


def test_resend_cooldown_window_daily_user_and_global_limits():
    _, SessionLocal = _make_session_factory()
    captured: list[dict] = []

    # 1. Cooldown check (60s)
    cfg_cool = _make_cfg(email_otp_resend_cooldown_seconds=60)
    with SessionLocal() as db:
        user = _seed_user(db, email="cool@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_cool, http_client=client)
            with pytest.raises(OTPIssueError) as exc:
                issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_cool, http_client=client, is_resend=True)
        assert exc.value.code == "OTP_RESEND_COOLDOWN"
        assert exc.value.status_code == 429
        assert exc.value.retry_after_seconds is not None and exc.value.retry_after_seconds >= 1

    # 2. Rolling window limit (1 initial + 2 resends = 3 allowed; 3rd resend rejected)
    cfg_win = _make_cfg(email_otp_resend_cooldown_seconds=0, email_otp_resend_limit=2)
    with SessionLocal() as db:
        user = _seed_user(db, email="win@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_win, http_client=client)
            issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_win, http_client=client, is_resend=True)
            issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_win, http_client=client, is_resend=True)
            with pytest.raises(OTPIssueError) as exc:
                issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_win, http_client=client, is_resend=True)
        assert exc.value.code == "OTP_RESEND_RATE_LIMITED"
        assert exc.value.status_code == 429

    # 3. Daily user limit (2/day)
    cfg_daily = _make_cfg(email_otp_resend_cooldown_seconds=0, email_otp_resend_limit=10, email_otp_daily_user_limit=2)
    with SessionLocal() as db:
        user = _seed_user(db, email="daily@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_daily, http_client=client)
            issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_daily, http_client=client)
            with pytest.raises(OTPIssueError) as exc:
                issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_daily, http_client=client)
        assert exc.value.code == "OTP_DAILY_LIMIT_EXCEEDED"
        assert exc.value.status_code == 429

    # 4. Global daily cap (2/day across all users)
    _, SessionLocalGlobal = _make_session_factory()
    cfg_global = _make_cfg(email_otp_resend_cooldown_seconds=0, email_global_daily_limit=2)
    with SessionLocalGlobal() as db:
        u1 = _seed_user(db, email="g1@example.com", verified=False)
        u2 = _seed_user(db, email="g2@example.com", verified=False)
        u3 = _seed_user(db, email="g3@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            issue_otp_challenge(db, user=u1, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_global, http_client=client)
            issue_otp_challenge(db, user=u2, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_global, http_client=client)
            with pytest.raises(OTPIssueError) as exc:
                issue_otp_challenge(db, user=u3, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_global, http_client=client)
        assert exc.value.code == "EMAIL_SERVICE_CAPACITY_LIMIT"
        assert exc.value.status_code in (429, 503)


def test_resend_5xx_outage_keeps_encrypted_outbox_and_reconciler_flushes_later():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg()
    captured_fail: list[dict] = []
    captured_ok: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="outage@example.com", verified=False)
        with _mock_resend_client(status_code=503, captured=captured_fail) as client:
            res = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        assert res.dispatched_now is False

        outbox = db.query(EmailDeliveryOutbox).filter(EmailDeliveryOutbox.user_id == user.user_id).one()
        assert outbox.status == "pending"
        assert outbox.html_body == ""
        assert outbox.encrypted_payload is not None

        # Make retry due now and flush via reconciler
        outbox.next_retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

        with _mock_resend_client(status_code=200, captured=captured_ok) as client:
            summary = flush_email_outbox(db, cfg=cfg, http_client=client, worker_id="test-reconciler")
        assert summary["sent"] == 1
        assert len(captured_ok) == 1
        otp = _extract_otp_from_captured(captured_ok[0])

        db.refresh(outbox)
        assert outbox.status == "sent"
        assert outbox.encrypted_payload is None
        assert outbox.payload_purged_at is not None

        v = verify_otp_challenge(db, challenge_id=res.challenge.challenge_id, otp=otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
        assert v.ok is True


def test_legacy_link_verification_invalidates_active_otp_and_vice_versa():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg()
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="compat@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            otp_res = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
            tok_row, _, _ = enqueue_and_try_send_verification(db, user=user, cfg=cfg, http_client=client)

        # Extract raw token from link email
        link_text = captured[-1]["json"]["text"]
        m = re.search(r"token=([A-Za-z0-9_\-]+)", link_text)
        assert m is not None
        raw_link_token = m.group(1)

        # Verify via legacy link -> must invalidate active OTP challenge
        verified_user, link_status = verify_email_token(db, raw_token=raw_link_token)
        assert link_status == "verified"
        assert verified_user is not None and verified_user.email_verified is True

        ch = db.get(EmailOTPChallenge, otp_res.challenge.challenge_id)
        assert ch.invalidated_at is not None
        assert db.get(EmailVerificationToken, tok_row.token_id).used_at is not None


def test_password_recovery_p1_cross_purpose_rejection_single_use_and_session_revocation():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg()
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="resetme@example.com", verified=True, password="OldPassword!123")
        # Create two active sessions that must be revoked on password reset
        s1, _ = create_server_session(db, profile_id=user.profile_id, user_id=user.user_id, is_anonymous=False, ttl_hours=24)
        s2, _ = create_server_session(db, profile_id=user.profile_id, user_id=user.user_id, is_anonymous=False, ttl_hours=24)

        with _mock_resend_client(status_code=200, captured=captured) as client:
            issued = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_PASSWORD_RESET, cfg=cfg, http_client=client)
        reset_otp = _extract_otp_from_captured(captured[-1])

        # Cross-purpose check: password_reset OTP cannot be used for signup verification!
        vr_cross = verify_otp_challenge(
            db, challenge_id=issued.challenge.challenge_id, otp=reset_otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg
        )
        assert vr_cross.ok is False
        assert vr_cross.reason == "not_found"

        # Verify with correct purpose -> receives single-use reset_token
        v = verify_otp_challenge(
            db, challenge_id=issued.challenge.challenge_id, otp=reset_otp, expected_purpose=OTP_PURPOSE_PASSWORD_RESET, cfg=cfg
        )
        assert v.ok is True
        assert v.reset_token is not None

        # Consume reset token -> updates password & revokes ALL sessions
        with _mock_resend_client(status_code=200, captured=captured) as client:
            updated_user, reason = consume_password_reset_authorization(
                db,
                raw_reset_token=v.reset_token,
                new_password_hash=hash_password("BrandNewPass!456"),
                cfg=cfg,
                http_client=client,
            )
        assert reason == "reset"
        assert updated_user is not None
        assert verify_password("BrandNewPass!456", updated_user.password_hash)
        assert not verify_password("OldPassword!123", updated_user.password_hash)

        db.refresh(s1)
        db.refresh(s2)
        assert s1.revoked_at is not None
        assert s2.revoked_at is not None

        # Replaying reset_token fails
        replay_user, replay_reason = consume_password_reset_authorization(
            db,
            raw_reset_token=v.reset_token,
            new_password_hash=hash_password("AnotherPass!789"),
            cfg=cfg,
        )
        assert replay_user is None
        assert replay_reason == "already_used"


# =============================================================================
# 3. HTTP API INTEGRATION TESTS (FastAPI TestClient)
# =============================================================================


def _override_db(SessionLocal):
    def _gen():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    return _gen


def test_api_register_verify_otp_login_and_unverified_enforcement(monkeypatch):
    _, SessionLocal = _make_session_factory()
    rate_limiter._hits.clear()
    captured: list[dict] = []

    monkeypatch.setattr(global_settings, "email_verification_required", True)
    monkeypatch.setattr(global_settings, "email_verification_method", "otp")
    monkeypatch.setattr(global_settings, "email_otp_hmac_secret", TEST_HMAC_SECRET)
    monkeypatch.setattr(global_settings, "email_outbox_encryption_key", TEST_OUTBOX_KEY)
    monkeypatch.setattr(global_settings, "resend_api_key", "re_test_key")
    monkeypatch.setattr(global_settings, "resend_from_email", "CodeDNA <verify@mail.codedna.in>")
    monkeypatch.setattr(global_settings, "cookie_secure", False)

    app.dependency_overrides[get_db] = _override_db(SessionLocal)
    try:
        orig_dispatch = dispatch_single_email

        def _patched_dispatch(db, delivery, *, cfg=None, http_client=None):
            with _mock_resend_client(status_code=200, captured=captured) as mock_client:
                return orig_dispatch(db, delivery, cfg=cfg, http_client=mock_client)

        with patch("backend.app.email.otp_service.dispatch_single_email", side_effect=_patched_dispatch), patch(
            "backend.app.email.resend_service.dispatch_single_email", side_effect=_patched_dispatch
        ):
            client = TestClient(app)

            # 1. Register -> 201, no session cookie, OTP dispatched
            r = client.post(
                "/api/v1/auth/register",
                json={"email": "apiuser@example.com", "password": "SecurePassword!9", "display_name": "API User"},
            )
            assert r.status_code == 201, r.text
            body = r.json()
            assert body["authenticated"] is False
            assert body["verification_required"] is True
            assert body["verification_method"] == "email_otp"
            assert body["email_masked"] == "ap***@example.com"
            challenge_id = body["challenge_id"]
            assert challenge_id
            assert AUTH_COOKIE_NAME not in r.cookies
            assert len(captured) == 1
            raw_otp = _extract_otp_from_captured(captured[0])

            # 2. Unverified login -> 403 EMAIL_NOT_VERIFIED
            r_login = client.post(
                "/api/v1/auth/login",
                json={"email": "apiuser@example.com", "password": "SecurePassword!9"},
            )
            assert r_login.status_code == 403
            assert r_login.json()["detail"]["code"] == "EMAIL_NOT_VERIFIED"

            # 3. Defense-in-depth: even if a session exists for an unverified user, resolve_actor rejects with 403
            with SessionLocal() as db:
                u = db.query(UserAccount).filter(UserAccount.email == "apiuser@example.com").one()
                _, stale_tok = create_server_session(
                    db, profile_id=u.profile_id, user_id=u.user_id, is_anonymous=False, ttl_hours=1
                )
            r_me_unverified = client.get("/api/v1/auth/me", cookies={AUTH_COOKIE_NAME: stale_tok})
            assert r_me_unverified.status_code == 403
            assert r_me_unverified.json()["detail"]["code"] == "EMAIL_NOT_VERIFIED"

            # 4. Verify OTP -> 200, sets HttpOnly session cookie
            r_ver = client.post(
                "/api/v1/auth/verify-otp",
                json={"challenge_id": challenge_id, "otp": raw_otp},
            )
            assert r_ver.status_code == 200, r_ver.text
            ver_body = r_ver.json()
            assert ver_body["verified"] is True
            assert ver_body["authenticated"] is True
            assert AUTH_COOKIE_NAME in r_ver.cookies

            # 5. Authenticated /api/v1/auth/me succeeds
            r_me = client.get("/api/v1/auth/me")
            assert r_me.status_code == 200
            assert r_me.json()["authenticated"] is True
            assert r_me.json()["email"] == "apiuser@example.com"

            # 6. Existing verified users remain unaffected
            with SessionLocal() as db:
                _seed_user(db, email="existing@example.com", verified=True, password="ExistingPass!1")
            r_exist = client.post(
                "/api/v1/auth/login",
                json={"email": "existing@example.com", "password": "ExistingPass!1"},
            )
            assert r_exist.status_code == 200
            assert r_exist.json()["authenticated"] is True
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_api_resend_otp_returns_429_with_retry_after_on_cooldown(monkeypatch):
    _, SessionLocal = _make_session_factory()
    rate_limiter._hits.clear()
    captured: list[dict] = []

    monkeypatch.setattr(global_settings, "email_verification_required", True)
    monkeypatch.setattr(global_settings, "email_verification_method", "otp")
    monkeypatch.setattr(global_settings, "email_otp_hmac_secret", TEST_HMAC_SECRET)
    monkeypatch.setattr(global_settings, "email_outbox_encryption_key", TEST_OUTBOX_KEY)
    monkeypatch.setattr(global_settings, "email_otp_resend_cooldown_seconds", 60)
    monkeypatch.setattr(global_settings, "resend_api_key", "re_test_key")
    monkeypatch.setattr(global_settings, "resend_from_email", "CodeDNA <verify@mail.codedna.in>")

    app.dependency_overrides[get_db] = _override_db(SessionLocal)
    try:
        orig_dispatch = dispatch_single_email

        def _patched_dispatch(db, delivery, *, cfg=None, http_client=None):
            with _mock_resend_client(status_code=200, captured=captured) as mock_client:
                return orig_dispatch(db, delivery, cfg=cfg, http_client=mock_client)

        with patch("backend.app.email.resend_service.dispatch_single_email", side_effect=_patched_dispatch):
            client = TestClient(app)
            r1 = client.post(
                "/api/v1/auth/register",
                json={"email": "coolapi@example.com", "password": "SecurePassword!9", "display_name": "Cool API"},
            )
            assert r1.status_code == 201
            cid = r1.json()["challenge_id"]
            r2 = client.post("/api/v1/auth/resend-otp", json={"challenge_id": cid})
            assert r2.status_code == 429
            assert "Retry-After" in r2.headers
            assert int(r2.headers["Retry-After"]) >= 1
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_api_forgot_password_non_enumeration_and_full_reset_flow(monkeypatch):
    _, SessionLocal = _make_session_factory()
    rate_limiter._hits.clear()
    captured: list[dict] = []

    monkeypatch.setattr(global_settings, "email_otp_hmac_secret", TEST_HMAC_SECRET)
    monkeypatch.setattr(global_settings, "email_outbox_encryption_key", TEST_OUTBOX_KEY)
    monkeypatch.setattr(global_settings, "resend_api_key", "re_test_key")
    monkeypatch.setattr(global_settings, "resend_from_email", "CodeDNA <verify@mail.codedna.in>")

    with SessionLocal() as db:
        _seed_user(db, email="realuser@example.com", verified=True, password="OldPassword!99")

    app.dependency_overrides[get_db] = _override_db(SessionLocal)
    try:
        orig_dispatch = dispatch_single_email

        def _patched_dispatch(db, delivery, *, cfg=None, http_client=None):
            with _mock_resend_client(status_code=200, captured=captured) as mock_client:
                return orig_dispatch(db, delivery, cfg=cfg, http_client=mock_client)

        with patch("backend.app.email.resend_service.dispatch_single_email", side_effect=_patched_dispatch):
            client = TestClient(app)
            # Non-existent email returns identical response shape & message (no account enumeration)
            r_unknown = client.post("/api/v1/auth/forgot-password", json={"email": "nobody@example.com"})
            r_known = client.post("/api/v1/auth/forgot-password", json={"email": "realuser@example.com"})
            assert r_unknown.status_code == 200
            assert r_known.status_code == 200
            assert r_unknown.json()["message"] == r_known.json()["message"]
            assert r_unknown.json()["accepted"] is True
            assert len(captured) == 1
            otp = _extract_otp_from_captured(captured[0])
            challenge_id = r_known.json()["challenge_id"]

            # Verify reset OTP -> get reset_token
            r_v = client.post("/api/v1/auth/verify-reset-otp", json={"challenge_id": challenge_id, "otp": otp})
            assert r_v.status_code == 200, r_v.text
            reset_token = r_v.json()["reset_token"]

            # Complete reset
            r_reset = client.post(
                "/api/v1/auth/reset-password",
                json={"reset_token": reset_token, "new_password": "NewPassword!999"},
            )
            assert r_reset.status_code == 200, r_reset.text

            # Login with new password succeeds
            r_login = client.post(
                "/api/v1/auth/login",
                json={"email": "realuser@example.com", "password": "NewPassword!999"},
            )
            assert r_login.status_code == 200
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_api_csrf_origin_mismatch_rejected_on_otp_endpoints():
    _, SessionLocal = _make_session_factory()
    app.dependency_overrides[get_db] = _override_db(SessionLocal)
    try:
        client = TestClient(app)
        for path, payload in [
            ("/api/v1/auth/verify-otp", {"challenge_id": "otp_1", "otp": "123456"}),
            ("/api/v1/auth/resend-otp", {"email": "a@b.com"}),
            ("/api/v1/auth/forgot-password", {"email": "a@b.com"}),
            ("/api/v1/auth/verify-reset-otp", {"challenge_id": "otp_1", "otp": "123456"}),
            ("/api/v1/auth/reset-password", {"reset_token": "x" * 20, "new_password": "NewPassword!1"}),
        ]:
            r = client.post(path, json=payload, headers={"Origin": "https://evil.attacker.invalid"})
            assert r.status_code == 403, f"CSRF check failed for {path}: {r.status_code}"
    finally:
        app.dependency_overrides.pop(get_db, None)


# =============================================================================
# 4. CONCURRENCY & ALEMBIC MIGRATION TESTS
# =============================================================================


def test_concurrent_verify_otp_single_winner():
    cfg = _make_cfg()
    captured: list[dict] = []

    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "race_otp.db"
        engine = create_engine(
            f"sqlite:///{db_file.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 15},
            future=True,
        )
        init_db(engine, seed=False)
        SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

        with SessionLocal() as db:
            user = _seed_user(db, email="race@example.com", verified=False)
            with _mock_resend_client(status_code=200, captured=captured) as client:
                issued = issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
            raw_otp = _extract_otp_from_captured(captured[0])
            cid = issued.challenge.challenge_id

        def _attempt(_):
            with SessionLocal() as thread_db:
                vr = verify_otp_challenge(
                    thread_db, challenge_id=cid, otp=raw_otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg
                )
                return ("ok" if vr.ok else "err", vr.reason)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(_attempt, range(6)))

        engine.dispose()

    successes = [o for o in outcomes if o[0] == "ok"]
    assert len(successes) == 1, f"Expected exactly 1 winner, got {outcomes}"


def test_concurrent_outbox_claim_lease_prevents_duplicate_dispatch():
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg()
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="lease@example.com", verified=False)
        with _mock_resend_client(status_code=503, captured=captured) as client:
            issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        outbox = db.query(EmailDeliveryOutbox).filter(EmailDeliveryOutbox.user_id == user.user_id).one()
        outbox.next_retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

        # Worker A claims the row with a 45s lease
        claimed_a = claim_pending_email_deliveries(db, worker_id="worker-a", limit=10)
        db.commit()
        assert len(claimed_a) == 1
        db.refresh(outbox)
        assert outbox.claimed_by == "worker-a"

        # Worker B cannot claim the same row while lease is active
        claimed_b = claim_pending_email_deliveries(db, worker_id="worker-b", limit=10)
        db.commit()
        assert len(claimed_b) == 0


def test_alembic_0010_upgrade_and_downgrade_cleanly():
    repo_root = Path(__file__).resolve().parents[2]
    alembic_ini = repo_root / "alembic.ini"
    assert alembic_ini.exists(), f"alembic.ini not found at {alembic_ini}"

    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "alembic_otp_test.db"
        db_url = f"sqlite:///{db_file.as_posix()}"

        alembic_cfg = AlembicConfig(str(alembic_ini))
        alembic_cfg.set_main_option("sqlalchemy.url", db_url)
        prev_env = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = db_url
        try:
            alembic_command.upgrade(alembic_cfg, "head")
            engine = create_engine(db_url)
            insp = inspect(engine)
            tables = set(insp.get_table_names())
            assert "email_otp_challenges" in tables
            assert "password_reset_authorizations" in tables
            outbox_cols = {c["name"] for c in insp.get_columns("email_delivery_outbox")}
            assert {
                "is_sensitive",
                "encrypted_payload",
                "encryption_key_version",
                "payload_purged_at",
                "expires_at",
                "claimed_by",
                "claim_expires_at",
            }.issubset(outbox_cols)
            engine.dispose()

            # Downgrade 0010 cleanly
            alembic_command.downgrade(alembic_cfg, "0009_external_integrations")
            engine2 = create_engine(db_url)
            tables_after = set(inspect(engine2).get_table_names())
            assert "email_otp_challenges" not in tables_after
            assert "password_reset_authorizations" not in tables_after
            engine2.dispose()
        finally:
            if prev_env is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev_env


# =============================================================================
# 5. NON-BLOCKING RESEND, QUOTA FLOOD PROTECTION, WEBHOOK & DUPLICATE RECOVERY
# =============================================================================


def test_slow_resend_does_not_block_concurrent_health_and_auth_requests(monkeypatch):
    """Simulate a slow 1.2s Resend response during /auth/register and prove concurrent
    /api/v1/health requests complete promptly without event-loop blocking.
    """
    import asyncio
    import time

    _, SessionLocal = _make_session_factory()
    rate_limiter._hits.clear()
    captured: list[dict] = []

    monkeypatch.setattr(global_settings, "email_verification_required", True)
    monkeypatch.setattr(global_settings, "email_verification_method", "otp")
    monkeypatch.setattr(global_settings, "email_otp_hmac_secret", TEST_HMAC_SECRET)
    monkeypatch.setattr(global_settings, "email_outbox_encryption_key", TEST_OUTBOX_KEY)
    monkeypatch.setattr(global_settings, "resend_api_key", "re_test_key")
    monkeypatch.setattr(global_settings, "resend_from_email", "CodeDNA <verify@mail.codedna.in>")

    orig_dispatch = dispatch_single_email

    def _slow_dispatch(db, delivery, *, cfg=None, http_client=None):
        time.sleep(1.2)
        with _mock_resend_client(status_code=200, captured=captured) as mock_client:
            return orig_dispatch(db, delivery, cfg=cfg, http_client=mock_client)

    app.dependency_overrides[get_db] = _override_db(SessionLocal)
    try:
        async def _run():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
                reg_task = asyncio.create_task(
                    ac.post(
                        "/api/v1/auth/register",
                        json={
                            "email": "slowresend@example.com",
                            "password": "StrongPassword!123",
                            "display_name": "Slow Resend",
                        },
                    )
                )
                await asyncio.sleep(0.1)
                t0 = time.perf_counter()
                health_responses = await asyncio.gather(*[ac.get("/api/v1/health") for _ in range(5)])
                health_elapsed = time.perf_counter() - t0
                reg_resp = await reg_task
                return reg_resp, health_responses, health_elapsed

        with patch("backend.app.email.resend_service.dispatch_single_email", side_effect=_slow_dispatch):
            reg_resp, health_responses, health_elapsed = asyncio.run(_run())

        assert reg_resp.status_code == 201, reg_resp.text
        assert all(r.status_code == 200 for r in health_responses)
        # All 5 /health calls MUST complete well before the 1.2s slow Resend call finishes
        assert health_elapsed < 0.8, f"Event loop blocked by slow Resend! health_elapsed={health_elapsed:.2f}s"
        assert len(captured) == 1
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_password_reset_headroom_survives_signup_email_flood():
    """Verify malicious signup flooding exhausts non-reset quota while preserving reserved
    headroom for legitimate password recovery, and hard-capping total outbound emails.
    """
    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg(
        email_otp_resend_cooldown_seconds=0,
        email_global_daily_limit=10,
        email_password_reset_reserved_daily=3,  # non-reset cap = 7, total cap = 10
    )
    captured: list[dict] = []

    with SessionLocal() as db:
        with _mock_resend_client(status_code=200, captured=captured) as client:
            # 7 signups succeed (exhausting non-reset pool)
            for i in range(7):
                u = _seed_user(db, email=f"flood{i}@example.com", verified=False)
                issue_otp_challenge(db, user=u, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)

            # 8th signup is blocked by non-reset pool
            u8 = _seed_user(db, email="flood8@example.com", verified=False)
            with pytest.raises(OTPIssueError) as exc_signup:
                issue_otp_challenge(db, user=u8, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
            assert exc_signup.value.code == "EMAIL_SERVICE_CAPACITY_LIMIT"

            # Legitimate password recovery STILL succeeds using the 3 reserved slots!
            for i in range(3):
                victim = _seed_user(db, email=f"legit{i}@example.com", verified=True)
                res = issue_otp_challenge(db, user=victim, purpose=OTP_PURPOSE_PASSWORD_RESET, cfg=cfg, http_client=client)
                assert res.dispatched_now is True

            # 11th total email (4th password reset) hits hard global cap of 10
            victim4 = _seed_user(db, email="legit4@example.com", verified=True)
            with pytest.raises(OTPIssueError) as exc_total:
                issue_otp_challenge(db, user=victim4, purpose=OTP_PURPOSE_PASSWORD_RESET, cfg=cfg, http_client=client)
            assert exc_total.value.code == "EMAIL_SERVICE_CAPACITY_LIMIT"


def test_duplicate_unverified_registration_recovery_and_takeover_protection(monkeypatch):
    _, SessionLocal = _make_session_factory()
    rate_limiter._hits.clear()
    captured: list[dict] = []

    monkeypatch.setattr(global_settings, "email_verification_required", True)
    monkeypatch.setattr(global_settings, "email_verification_method", "otp")
    monkeypatch.setattr(global_settings, "email_otp_hmac_secret", TEST_HMAC_SECRET)
    monkeypatch.setattr(global_settings, "email_outbox_encryption_key", TEST_OUTBOX_KEY)
    monkeypatch.setattr(global_settings, "email_otp_resend_cooldown_seconds", 0)
    monkeypatch.setattr(global_settings, "resend_api_key", "re_test_key")
    monkeypatch.setattr(global_settings, "resend_from_email", "CodeDNA <verify@mail.codedna.in>")

    orig_dispatch = dispatch_single_email

    def _patched_dispatch(db, delivery, *, cfg=None, http_client=None):
        with _mock_resend_client(status_code=200, captured=captured) as mock_client:
            return orig_dispatch(db, delivery, cfg=cfg, http_client=mock_client)

    app.dependency_overrides[get_db] = _override_db(SessionLocal)
    try:
        with patch("backend.app.email.resend_service.dispatch_single_email", side_effect=_patched_dispatch):
            client = TestClient(app)
            r1 = client.post(
                "/api/v1/auth/register",
                json={"email": "recover@example.com", "password": "MyPassword!1", "display_name": "Recover Me"},
            )
            assert r1.status_code == 201
            cid1 = r1.json()["challenge_id"]

            # Attacker trying to take over unverified email with different password gets 409
            r_bad = client.post(
                "/api/v1/auth/register",
                json={"email": "recover@example.com", "password": "WrongPassword!9", "display_name": "Attacker"},
            )
            assert r_bad.status_code == 409

            # Legitimate user retrying with exact same password recovers a fresh challenge_id
            r2 = client.post(
                "/api/v1/auth/register",
                json={"email": "recover@example.com", "password": "MyPassword!1", "display_name": "Recover Me"},
            )
            assert r2.status_code == 201
            assert r2.json()["challenge_id"] != cid1
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_email_delivery_delayed_webhook_never_regresses_purged_sent_row():
    from backend.app.email.resend_service import process_resend_webhook_event

    _, SessionLocal = _make_session_factory()
    cfg = _make_cfg()
    captured: list[dict] = []

    with SessionLocal() as db:
        user = _seed_user(db, email="delayed@example.com", verified=False)
        with _mock_resend_client(status_code=200, captured=captured) as client:
            issue_otp_challenge(db, user=user, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
        outbox = db.query(EmailDeliveryOutbox).filter(EmailDeliveryOutbox.user_id == user.user_id).one()
        assert outbox.status == "sent"
        assert outbox.encrypted_payload is None
        msg_id = outbox.provider_message_id

        res = process_resend_webhook_event(db, {"type": "email.delivery_delayed", "data": {"email_id": msg_id}})
        assert res["idempotent_noop"] is True
        db.refresh(outbox)
        assert outbox.status == "sent"


# =============================================================================
# 6. POSTGRESQL 16 CONCURRENCY, SKIP LOCKED & MIGRATION RELEASE GATE TESTS
# =============================================================================


def _pg_url() -> str | None:
    return (os.getenv("CODEDNA_TEST_POSTGRES_URL") or "").strip() or None


@pytest.mark.skipif(not _pg_url(), reason="Requires CODEDNA_TEST_POSTGRES_URL pointing to isolated PostgreSQL 16")
def test_pg16_full_otp_concurrency_skip_locked_quotas_and_migration():
    """Executes all PostgreSQL 16 release-gate concurrency & schema checks against an
    isolated PostgreSQL 16 database using independent connections per worker thread.
    """
    from sqlalchemy import text as sa_text
    from sqlalchemy.exc import IntegrityError

    pg_url = _pg_url()
    assert pg_url is not None
    repo_root = Path(__file__).resolve().parents[2]
    alembic_ini = repo_root / "alembic.ini"

    engine = create_engine(pg_url, pool_size=16, max_overflow=16, future=True)
    # Clean schema in isolated CI/test DB before running full Alembic upgrade
    with engine.begin() as conn:
        conn.execute(sa_text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(sa_text("CREATE SCHEMA public"))

    alembic_cfg = AlembicConfig(str(alembic_ini))
    alembic_cfg.set_main_option("sqlalchemy.url", pg_url)
    prev_env = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = pg_url
    try:
        alembic_command.upgrade(alembic_cfg, "head")
        PGSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        cfg = _make_cfg(
            email_otp_resend_cooldown_seconds=60,
            email_global_daily_limit=50,
            email_password_reset_reserved_daily=10,
        )

        # 1. Verify PostgreSQL partial unique index rejects duplicate active (user_id, purpose)
        with PGSession() as db:
            u_idx = _seed_user(db, email="pgidx@example.com", verified=False)
            now = datetime.now(timezone.utc)
            db.add(
                EmailOTPChallenge(
                    challenge_id="otp_pg_u1",
                    user_id=u_idx.user_id,
                    purpose=OTP_PURPOSE_SIGNUP,
                    otp_hash="h1",
                    key_version="v1",
                    created_at=now,
                    expires_at=now + timedelta(minutes=5),
                    attempts=0,
                    max_attempts=5,
                    updated_at=now,
                )
            )
            db.commit()
            db.add(
                EmailOTPChallenge(
                    challenge_id="otp_pg_u2",
                    user_id=u_idx.user_id,
                    purpose=OTP_PURPOSE_SIGNUP,
                    otp_hash="h2",
                    key_version="v1",
                    created_at=now,
                    expires_at=now + timedelta(minutes=5),
                    attempts=0,
                    max_attempts=5,
                    updated_at=now,
                )
            )
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        # 2. Concurrent correct OTP submissions -> exactly 1 winner
        captured: list[dict] = []
        with PGSession() as db:
            u_win = _seed_user(db, email="pgwin@example.com", verified=False)
            with _mock_resend_client(status_code=200, captured=captured) as client:
                issued = issue_otp_challenge(db, user=u_win, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
            win_otp = _extract_otp_from_captured(captured[-1])
            win_cid = issued.challenge.challenge_id

        def _verify_worker(_):
            with PGSession() as tdb:
                vr = verify_otp_challenge(tdb, challenge_id=win_cid, otp=win_otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg)
                return vr.ok

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            win_results = list(pool.map(_verify_worker, range(8)))
        assert sum(1 for ok in win_results if ok) == 1

        # 3. Concurrent failed attempts -> exact atomic persistence & lockout at 5
        with PGSession() as db:
            u_fail = _seed_user(db, email="pgfail@example.com", verified=False)
            with _mock_resend_client(status_code=200, captured=captured) as client:
                issued_f = issue_otp_challenge(db, user=u_fail, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
            real_f = _extract_otp_from_captured(captured[-1])
            wrong_f = "000000" if real_f != "000000" else "999999"
            fail_cid = issued_f.challenge.challenge_id

        def _fail_worker(_):
            with PGSession() as tdb:
                return verify_otp_challenge(tdb, challenge_id=fail_cid, otp=wrong_f, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg).reason

        with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
            fail_reasons = list(pool.map(_fail_worker, range(7)))
        with PGSession() as db:
            ch_f = db.get(EmailOTPChallenge, fail_cid)
            assert ch_f.attempts == 5
            assert ch_f.invalidated_at is not None
        assert "max_attempts" in fail_reasons

        # 4. Concurrent resend + verify race -> zero AB-BA deadlock, cooldown respected
        with PGSession() as db:
            u_race = _seed_user(db, email="pgrace@example.com", verified=False)
            cfg_zero_cd = _make_cfg(email_otp_resend_cooldown_seconds=0, email_global_daily_limit=50)
            with _mock_resend_client(status_code=200, captured=captured) as client:
                iss_r = issue_otp_challenge(db, user=u_race, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_zero_cd, http_client=client)
            race_cid = iss_r.challenge.challenge_id
            race_otp = _extract_otp_from_captured(captured[-1])
            race_uid = u_race.user_id

        def _race_op(i):
            with PGSession() as tdb:
                if i % 2 == 0:
                    return ("verify", verify_otp_challenge(tdb, challenge_id=race_cid, otp=race_otp, expected_purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_zero_cd).reason)
                else:
                    u_local = tdb.get(UserAccount, race_uid)
                    try:
                        with _mock_resend_client(status_code=200) as cli:
                            issue_otp_challenge(tdb, user=u_local, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, is_resend=True, http_client=cli)
                        return ("resend", "ok")
                    except OTPIssueError as exc:
                        return ("resend", exc.code)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            race_outcomes = list(pool.map(_race_op, range(6)))
        assert len(race_outcomes) == 6  # Completed with zero PostgreSQL deadlocks

        # 5. Concurrent FOR UPDATE SKIP LOCKED outbox claim + stale lease crash recovery
        with PGSession() as db:
            u_ob = _seed_user(db, email="pgoutbox@example.com", verified=False)
            with _mock_resend_client(status_code=503) as client:
                iss_ob = issue_otp_challenge(db, user=u_ob, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg, http_client=client)
            ob = db.get(EmailDeliveryOutbox, iss_ob.delivery.delivery_id)
            ob.next_retry_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            ob.claimed_by = None
            ob.claim_expires_at = None
            db.commit()
            ob_id = ob.delivery_id

        def _claim_worker(idx):
            with PGSession() as tdb:
                return claim_pending_email_deliveries(tdb, worker_id=f"pg-w-{idx}", limit=10)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            claims = list(pool.map(_claim_worker, range(6)))
        winners = [c for c in claims if ob_id in c]
        assert len(winners) == 1  # Exactly one worker claimed the row via SKIP LOCKED

        # Simulate worker crash -> expire lease -> recovery worker claims & dispatches
        with PGSession() as db:
            ob = db.get(EmailDeliveryOutbox, ob_id)
            ob.claim_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            db.commit()
            with _mock_resend_client(status_code=200) as client:
                summary = flush_email_outbox(db, cfg=cfg, http_client=client, worker_id="pg-recovery")
            assert summary["sent"] >= 1
            db.refresh(ob)
            assert ob.status == "sent"
            assert ob.encrypted_payload is None

        # 6. Concurrent password-reset authorization consumption -> exactly 1 succeeds
        with PGSession() as db:
            u_pr = _seed_user(db, email="pgreset@example.com", verified=True, password="OldPassword!1")
            s1, _ = create_server_session(db, profile_id=u_pr.profile_id, user_id=u_pr.user_id, is_anonymous=False, ttl_hours=24)
            with _mock_resend_client(status_code=200, captured=captured) as client:
                iss_pr = issue_otp_challenge(db, user=u_pr, purpose=OTP_PURPOSE_PASSWORD_RESET, cfg=cfg, http_client=client)
            pr_otp = _extract_otp_from_captured(captured[-1])
            vr_pr = verify_otp_challenge(db, challenge_id=iss_pr.challenge.challenge_id, otp=pr_otp, expected_purpose=OTP_PURPOSE_PASSWORD_RESET, cfg=cfg)
            assert vr_pr.ok and vr_pr.reset_token
            pr_token = vr_pr.reset_token
            s1_id = s1.session_id

        def _reset_worker(_):
            with PGSession() as tdb:
                u_out, rsn = consume_password_reset_authorization(
                    tdb,
                    raw_reset_token=pr_token,
                    new_password_hash=hash_password("NewPGPass!999"),
                    cfg=cfg,
                    dispatch_confirmation_immediately=False,
                )
                return rsn == "reset"

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            reset_wins = list(pool.map(_reset_worker, range(6)))
        assert sum(1 for w in reset_wins if w) == 1
        with PGSession() as db:
            from database.models import UserSession

            assert db.get(UserSession, s1_id).revoked_at is not None

        # 7. Concurrent global email quota enforcement (atomic across PG connections)
        with PGSession() as db:
            db.execute(sa_text("DELETE FROM usage_quotas WHERE bucket LIKE 'daily_global_email_%'"))
            db.commit()
            quota_users = [_seed_user(db, email=f"pgq{i}@example.com", verified=False).user_id for i in range(10)]
        cfg_q = _make_cfg(email_global_daily_limit=4, email_password_reset_reserved_daily=0)

        def _quota_worker(uid):
            with PGSession() as tdb:
                u_local = tdb.get(UserAccount, uid)
                try:
                    issue_otp_challenge(tdb, user=u_local, purpose=OTP_PURPOSE_SIGNUP, cfg=cfg_q, dispatch_immediately=False)
                    return True
                except OTPIssueError:
                    return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            q_results = list(pool.map(_quota_worker, quota_users))
        assert sum(1 for ok in q_results if ok) == 4

        # 8. Downgrade & re-upgrade cleanly on PG16
        alembic_command.downgrade(alembic_cfg, "0009_external_integrations")
        alembic_command.upgrade(alembic_cfg, "head")
    finally:
        engine.dispose()
        if prev_env is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_env
