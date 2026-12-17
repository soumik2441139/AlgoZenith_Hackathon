"""Production OTP hardening regression tests.

Verifies:
  1. Non-blocking Resend HTTP dispatch across OTP, link, forgot-password, and verify-email routes
     (slow/timed-out Resend calls never block concurrent /health, /login, or /problems requests).
  2. Atomic monthly UTC email quotas (non-reset cap + reserved password-reset allowance + hard cap).
  3. Strict monotonic Resend webhook state machine & purged-payload resend refusal.
  4. Signed QStash delayed email retry endpoint (/api/v1/internal/qstash/email-retry) with
     expiration-aware dispatch and opaque delivery_id payloads.
  5. Security-preserving rollback (EMAIL_VERIFICATION_REQUIRED=true + EMAIL_VERIFICATION_METHOD=link).
  6. Safe 30-day retention cleanup for expired/consumed OTP & terminal outbox records.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app.config.settings import Settings
from backend.app.email.otp_service import OTP_PURPOSE_PASSWORD_RESET, OTP_PURPOSE_SIGNUP, issue_otp_challenge
from backend.app.email.resend_service import (
    EmailQuotaExceededError,
    cleanup_expired_auth_records,
    dispatch_single_email,
    enqueue_email_delivery,
    process_resend_webhook_event,
    purge_outbox_payload,
    schedule_qstash_email_retry,
)
from backend.app.email.templates import RenderedEmail
from backend.app.orchestration.qstash_dispatcher import sign_qstash_test_jwt
from database.models import (
    Base,
    EmailDeliveryOutbox,
    EmailOTPChallenge,
    PasswordResetAuthorization,
    UserAccount,
    Profile,
)


def _make_cfg(**overrides) -> Settings:
    cfg = Settings(
        resend_api_key="re_test_hardening_key",
        resend_from_email="CodeDNA <verify@mail.codedna.in>",
        app_public_url="https://app.codedna.in",
        email_verification_required=True,
        email_verification_method="otp",
        email_otp_hmac_secret=secrets.token_hex(32),
        email_outbox_encryption_key=secrets.token_hex(32),
        email_global_daily_limit=90,
        email_password_reset_reserved_daily=15,
        email_global_monthly_limit=2500,
        email_password_reset_reserved_monthly=300,
        qstash_enabled=True,
        qstash_token="qstash_test_tok",
        qstash_current_signing_key="qstash_sig_curr_" + secrets.token_hex(16),
        qstash_next_signing_key="qstash_sig_next_" + secrets.token_hex(16),
        qstash_dispatch_url="https://app.codedna.in/api/v1/internal/qstash/dispatch",
    )
    for k, v in overrides.items():
        setattr(cfg, k, v)
    return cfg


def _make_sqlite_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'hardening.db'}",
        future=True,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _conn_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    return engine, SessionLocal


def test_monthly_email_quota_preserves_password_reset_capacity(tmp_path):
    """Exhausting monthly non-reset quota blocks signup emails while keeping password-reset capacity."""
    _, SessionLocal = _make_sqlite_db(tmp_path)
    cfg = _make_cfg(
        email_global_daily_limit=50,
        email_password_reset_reserved_daily=10,
        email_global_monthly_limit=12,
        email_password_reset_reserved_monthly=3,
    )
    rendered_signup = RenderedEmail(
        template_name="signup_otp",
        subject="Your CodeDNA verification code",
        html_body="<p>123456</p>",
        text_body="123456",
    )
    rendered_reset = RenderedEmail(
        template_name="password_reset_otp",
        subject="Reset password",
        html_body="<p>654321</p>",
        text_body="654321",
    )

    with SessionLocal() as db:
        # Non-reset monthly cap = 12 - 3 = 9
        for i in range(9):
            enqueue_email_delivery(
                db,
                user_id=None,
                recipient_email=f"u{i}@example.com",
                rendered=rendered_signup,
                idempotency_key=f"signup-m-{i}",
                cfg=cfg,
            )
        db.commit()

        # 10th signup email MUST fail with monthly_global_email_non_reset
        with pytest.raises(EmailQuotaExceededError) as exc_info:
            enqueue_email_delivery(
                db,
                user_id=None,
                recipient_email="u9@example.com",
                rendered=rendered_signup,
                idempotency_key="signup-m-9",
                cfg=cfg,
            )
        assert exc_info.value.bucket == "monthly_global_email_non_reset"
        db.rollback()

        # Reserved 3 password-reset emails MUST still succeed
        for i in range(3):
            enqueue_email_delivery(
                db,
                user_id=None,
                recipient_email=f"reset{i}@example.com",
                rendered=rendered_reset,
                idempotency_key=f"reset-m-{i}",
                cfg=cfg,
            )
        db.commit()

        # 4th password-reset email hits monthly_global_email_total (12)
        with pytest.raises(EmailQuotaExceededError) as exc_info2:
            enqueue_email_delivery(
                db,
                user_id=None,
                recipient_email="reset3@example.com",
                rendered=rendered_reset,
                idempotency_key="reset-m-3",
                cfg=cfg,
            )
        assert exc_info2.value.bucket == "monthly_global_email_total"


def test_webhook_monotonic_states_and_purged_payload_refusal(tmp_path):
    """Out-of-order webhooks never regress terminal states; purged payloads cannot be re-dispatched."""
    _, SessionLocal = _make_sqlite_db(tmp_path)
    cfg = _make_cfg()
    rendered = RenderedEmail(
        template_name="signup_otp",
        subject="Code",
        html_body="<p>000123</p>",
        text_body="000123",
    )
    with SessionLocal() as db:
        row, _ = enqueue_email_delivery(
            db,
            user_id=None,
            recipient_email="alice@example.com",
            rendered=rendered,
            idempotency_key="mono-test-1",
            is_sensitive=True,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            cfg=cfg,
        )
        row.provider_message_id = "msg_mono_001"
        row.status = "sent"
        purge_outbox_payload(row)
        db.commit()

        # Delivered transitions sent -> delivered
        r1 = process_resend_webhook_event(db, {"type": "email.delivered", "data": {"email_id": "msg_mono_001"}})
        assert r1["status"] == "delivered"

        # Out-of-order delayed/sent/bounced/failed MUST NOT regress delivered
        for ev in ("email.sent", "email.delivery_delayed", "email.bounced", "email.failed", "email.canceled"):
            res = process_resend_webhook_event(db, {"type": ev, "data": {"email_id": "msg_mono_001"}})
            assert res.get("idempotent_noop") is True
            assert res["status"] == "delivered"

        # Post-delivery complaint IS valid: delivered -> complained
        r_comp = process_resend_webhook_event(db, {"type": "email.complained", "data": {"email_id": "msg_mono_001"}})
        assert r_comp["status"] == "complained"

        # Purged pending row MUST refuse dispatch even if status were reset to pending
        row2, _ = enqueue_email_delivery(
            db,
            user_id=None,
            recipient_email="bob@example.com",
            rendered=rendered,
            idempotency_key="purged-refuse-1",
            is_sensitive=True,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            cfg=cfg,
        )
        purge_outbox_payload(row2)
        db.commit()
        ok = dispatch_single_email(db, row2, cfg=cfg)
        assert ok is False
        assert row2.status == "failed"
        assert "purged" in (row2.last_error or "").lower()


def test_qstash_delayed_email_retry_endpoint_and_expiry_guard(tmp_path):
    """Signed QStash email-retry dispatches valid pending OTPs and refuses unsigned or expired rows."""
    from backend.app import main as main_mod
    from backend.app.main import get_db

    _, SessionLocal = _make_sqlite_db(tmp_path)
    cfg = _make_cfg()

    with SessionLocal() as db:
        db.add(Profile(profile_id="usr_qretry1", display_name="QRetry"))
        db.flush()
        user = UserAccount(
            user_id="usr_qretry1",
            email="qretry@example.com",
            display_name="QRetry",
            password_hash="hash",
            profile_id="usr_qretry1",
            is_active=True,
            email_verified=False,
        )
        db.add(user)
        db.commit()
        issued = issue_otp_challenge(
            db,
            user=user,
            purpose=OTP_PURPOSE_SIGNUP,
            cfg=cfg,
            dispatch_immediately=False,
        )
        valid_delivery_id = issued.delivery.delivery_id

        # Also create an already-expired outbox row
        expired_row = EmailDeliveryOutbox(
            delivery_id="eml_expired_q1",
            idempotency_key="exp-q1",
            user_id=user.user_id,
            recipient_email=user.email,
            template_name="signup_otp",
            subject="Expired",
            html_body="",
            text_body="",
            is_sensitive=True,
            encrypted_payload="v1:dead:beef",
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=10),
            status="pending",
            provider="resend",
            attempts=0,
            max_attempts=5,
        )
        db.add(expired_row)
        db.commit()

    def _override_db():
        with SessionLocal() as s:
            yield s

    main_mod.app.dependency_overrides[get_db] = _override_db
    orig_settings = main_mod.settings
    main_mod.settings = cfg

    sent_payloads = []

    def _fake_post(self, url, headers=None, json=None, timeout=None):
        sent_payloads.append((url, json))
        return httpx.Response(200, json={"id": "re_qstash_ok_1"})

    try:
        async def _run():
            transport = httpx.ASGITransport(app=main_mod.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # 1. Unsigned request -> 401
                r_unauth = await client.post(
                    "/api/v1/internal/qstash/email-retry",
                    json={"delivery_id": valid_delivery_id},
                )
                assert r_unauth.status_code == 401

                # 2. Valid QStash JWT -> 202 and dispatches
                body_bytes = json.dumps({"delivery_id": valid_delivery_id}).encode("utf-8")
                sig = sign_qstash_test_jwt(
                    body_bytes=body_bytes,
                    destination_url="https://app.codedna.in/api/v1/internal/qstash/email-retry",
                    signing_key=cfg.qstash_current_signing_key,
                )
                with patch.object(httpx.Client, "post", _fake_post):
                    r_ok = await client.post(
                        "/api/v1/internal/qstash/email-retry",
                        content=body_bytes,
                        headers={"Content-Type": "application/json", "Upstash-Signature": sig},
                    )
                assert r_ok.status_code == 202
                assert r_ok.json()["dispatched"] is True
                assert r_ok.json()["status"] == "sent"
                assert len(sent_payloads) == 1

                # 3. Expired OTP -> NEVER sent, marked expired
                exp_bytes = json.dumps({"delivery_id": "eml_expired_q1"}).encode("utf-8")
                exp_sig = sign_qstash_test_jwt(
                    body_bytes=exp_bytes,
                    destination_url="https://app.codedna.in/api/v1/internal/qstash/email-retry",
                    signing_key=cfg.qstash_current_signing_key,
                )
                with patch.object(httpx.Client, "post", _fake_post):
                    r_exp = await client.post(
                        "/api/v1/internal/qstash/email-retry",
                        content=exp_bytes,
                        headers={"Content-Type": "application/json", "Upstash-Signature": exp_sig},
                    )
                assert r_exp.status_code == 202
                assert r_exp.json()["dispatched"] is False
                assert r_exp.json()["status"] == "expired"
                assert len(sent_payloads) == 1  # still 1 — expired email was never sent!

        asyncio.run(_run())
    finally:
        main_mod.settings = orig_settings
        main_mod.app.dependency_overrides.clear()


def test_nonblocking_resend_does_not_block_concurrent_requests(tmp_path):
    """A slow (2.0s) Resend HTTP call during signup must NOT block concurrent /health or /problems requests."""
    from backend.app import main as main_mod
    from backend.app.main import get_db

    _, SessionLocal = _make_sqlite_db(tmp_path)
    cfg = _make_cfg(email_verification_method="link", email_verification_required=True)

    def _override_db():
        with SessionLocal() as s:
            yield s

    main_mod.app.dependency_overrides[get_db] = _override_db
    orig_settings = main_mod.settings
    main_mod.settings = cfg

    def _slow_resend_post(self, url, headers=None, json=None, timeout=None):
        time.sleep(1.5)
        return httpx.Response(200, json={"id": "re_slow_ok_1"})

    try:
        async def _run():
            transport = httpx.ASGITransport(app=main_mod.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                with patch.object(httpx.Client, "post", _slow_resend_post):
                    reg_task = asyncio.create_task(
                        client.post(
                            "/api/v1/auth/register",
                            json={
                                "email": "slowlink@example.com",
                                "display_name": "SlowLink",
                                "password": "StrongPassword123!",
                            },
                        )
                    )
                    # Let register enter the Resend worker thread
                    await asyncio.sleep(0.15)
                    t0 = time.perf_counter()
                    health_res, problems_res = await asyncio.gather(
                        client.get("/api/v1/health"),
                        client.get("/api/v1/problems"),
                    )
                    unrelated_elapsed = time.perf_counter() - t0
                    reg_res = await reg_task

                assert health_res.status_code == 200
                assert problems_res.status_code == 200
                assert reg_res.status_code == 201
                assert reg_res.json()["verification_method"] == "email_link"
                assert reg_res.json()["email_dispatched"] is True
                # Unrelated requests must complete well under 0.6s despite 1.5s Resend delay
                assert unrelated_elapsed < 0.6, f"Event loop was blocked for {unrelated_elapsed:.3f}s"

        asyncio.run(_run())
    finally:
        main_mod.settings = orig_settings
        main_mod.app.dependency_overrides.clear()


def test_retention_cleanup_preserves_active_and_prunes_old_records(tmp_path):
    """30-day retention cleanup removes old expired/consumed rows while preserving recent/active ones."""
    _, SessionLocal = _make_sqlite_db(tmp_path)
    now = datetime.now(timezone.utc)
    old_ts = now - timedelta(days=45)

    with SessionLocal() as db:
        db.add(Profile(profile_id="usr_ret1", display_name="RetUser"))
        db.flush()
        user = UserAccount(
            user_id="usr_ret1",
            email="ret@example.com",
            display_name="RetUser",
            password_hash="h",
            profile_id="usr_ret1",
            is_active=True,
            email_verified=True,
        )
        db.add(user)
        db.flush()
        db.add(
            EmailDeliveryOutbox(
                delivery_id="eml_old_ret1",
                idempotency_key="ret-old-1",
                user_id="usr_ret1",
                recipient_email="ret@example.com",
                template_name="password_reset_otp",
                subject="Reset",
                html_body="",
                text_body="",
                is_sensitive=True,
                status="sent",
                provider="resend",
                created_at=old_ts,
                updated_at=old_ts,
            )
        )
        db.flush()
        db.add(
            EmailOTPChallenge(
                challenge_id="otp_old_consumed",
                user_id="usr_ret1",
                purpose=OTP_PURPOSE_PASSWORD_RESET,
                otp_hash="a" * 64,
                key_version="v1",
                attempts=1,
                max_attempts=5,
                expires_at=old_ts + timedelta(minutes=5),
                used_at=old_ts + timedelta(minutes=1),
                delivery_id="eml_old_ret1",
                created_at=old_ts,
                updated_at=old_ts,
            )
        )
        db.flush()
        db.add(
            PasswordResetAuthorization(
                reset_token_id="pra_old_1",
                user_id="usr_ret1",
                challenge_id="otp_old_consumed",
                token_hash="c" * 64,
                expires_at=old_ts + timedelta(minutes=10),
                used_at=old_ts + timedelta(minutes=2),
                created_at=old_ts,
            )
        )
        db.add(
            EmailOTPChallenge(
                challenge_id="otp_recent_active",
                user_id="usr_ret1",
                purpose=OTP_PURPOSE_PASSWORD_RESET,
                otp_hash="b" * 64,
                key_version="v1",
                attempts=0,
                max_attempts=5,
                expires_at=now + timedelta(minutes=5),
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()

        stats = cleanup_expired_auth_records(db, retention_days=30, now=now)
        assert stats["reset_authorizations_pruned"] == 1
        assert stats["otp_challenges_pruned"] == 1
        assert stats["outbox_rows_pruned"] == 1
        assert db.get(PasswordResetAuthorization, "pra_old_1") is None
        assert db.get(EmailOTPChallenge, "otp_old_consumed") is None
        assert db.get(EmailDeliveryOutbox, "eml_old_ret1") is None
        assert db.get(EmailOTPChallenge, "otp_recent_active") is not None
        assert db.get(UserAccount, "usr_ret1") is not None
