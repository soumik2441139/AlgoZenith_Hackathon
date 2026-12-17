"""Offline regression tests for CodeDNA V2 Sentry observability & Resend email verification.

NOTE: Created under the consolidated V2 development policy (zero live Sentry/Resend traffic).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.config.settings import Settings
from backend.app.email.resend_service import (
    create_verification_token,
    dispatch_single_email,
    enqueue_and_try_send_verification,
    get_email_provider_status,
    hash_verification_token,
    process_resend_webhook_event,
    verify_email_token,
    verify_resend_webhook_signature,
)
from backend.app.email.templates import (
    render_account_verification_email,
    render_verification_confirmed_email,
    render_verification_reminder_email,
)
from backend.app.security.monitoring import scrub_sentry_breadcrumb, scrub_sentry_event
from database.db import init_db
from database.models import EmailDeliveryOutbox, EmailVerificationToken, Profile, UserAccount


def _make_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    init_db(engine, seed=False)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def test_sentry_event_and_breadcrumb_scrubbing_removes_code_secrets_and_tokens():
    raw_event = {
        "request": {
            "cookies": "codedna_session=secret-cookie",
            "headers": {"Authorization": "Bearer secret", "X-CSRF-Token": "csrf-val", "Svix-Signature": "v1,abc"},
            "data": '{"source_code": "int main(){}", "password": "secret"}',
            "query_string": "token=raw-email-token-123",
        },
        "extra": {
            "source_code": "int main(){return 0;}",
            "stdin": "3\n-1 -2 -3\n",
            "stdout": "-1\n",
            "resend_api_key": "re_secret",
            "verification_token": "raw-tok",
            "job_id": "job_12345",
        },
    }
    cleaned = scrub_sentry_event(raw_event)
    assert cleaned["request"]["cookies"] == "[REDACTED]"
    assert cleaned["request"]["headers"]["Authorization"] == "[REDACTED]"
    assert cleaned["request"]["headers"]["X-CSRF-Token"] == "[REDACTED]"
    assert cleaned["request"]["headers"]["Svix-Signature"] == "[REDACTED]"
    assert cleaned["request"]["data"] == "[REDACTED_BODY]"
    assert cleaned["request"]["query_string"] == "[REDACTED_QUERY]"
    assert cleaned["extra"]["source_code"] == "[REDACTED]"
    assert cleaned["extra"]["stdin"] == "[REDACTED]"
    assert cleaned["extra"]["stdout"] == "[REDACTED]"
    assert cleaned["extra"]["resend_api_key"] == "[REDACTED]"
    assert cleaned["extra"]["verification_token"] == "[REDACTED]"
    # Safe non-PII operational metadata survives
    assert cleaned["extra"]["job_id"] == "job_12345"

    crumb = scrub_sentry_breadcrumb(
        {"category": "http", "data": {"url": "https://codedna.dev/verify-email?token=secret123", "password": "pw"}}
    )
    assert "secret123" not in crumb["data"]["url"]
    assert crumb["data"]["password"] == "[REDACTED]"


def test_email_verification_token_is_hashed_single_use_and_time_limited():
    SessionFactory = _make_session_factory()
    with SessionFactory() as db:
        db.add(Profile(profile_id="u_1", display_name="Alice"))
        db.add(
            UserAccount(
                user_id="u_1",
                email="alice@example.com",
                display_name="Alice",
                password_hash="hash",
                profile_id="u_1",
                is_active=True,
                email_verified=False,
            )
        )
        db.commit()

        row1, raw1 = create_verification_token(db, user_id="u_1", ttl_seconds=3600)
        assert row1.token_hash == hash_verification_token(raw1)
        assert row1.token_hash != raw1  # Raw token never stored

        # Issuing a second token supersedes/invalidates the first token
        row2, raw2 = create_verification_token(db, user_id="u_1", ttl_seconds=3600)
        db.commit()

        _, reason1 = verify_email_token(db, raw_token=raw1)
        assert reason1 == "invalidated"

        user, reason2 = verify_email_token(db, raw_token=raw2)
        assert reason2 == "verified" and user is not None and user.email_verified is True

        # Single-use: second attempt must fail
        _, reason_replay = verify_email_token(db, raw_token=raw2)
        assert reason_replay == "already_used"

        # Expired token must fail
        exp_row, raw_exp = create_verification_token(db, user_id="u_1", ttl_seconds=60)
        exp_row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()
        _, reason_exp = verify_email_token(db, raw_token=raw_exp)
        assert reason_exp == "expired"


def test_resend_outbox_delivery_and_webhook_signature_verification():
    SessionFactory = _make_session_factory()
    cfg = Settings(
        resend_api_key="re_test_key_offline_only",
        resend_from_email="noreply@verified.codedna.example",
        resend_webhook_secret="whsec_" + base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii"),
        app_public_url="https://codedna.example",
        email_verification_required=True,
    )

    captured_headers: dict[str, str] = {}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(200, json={"id": "re_msg_999"})

    client = httpx.Client(transport=httpx.MockTransport(mock_handler))

    with SessionFactory() as db:
        db.add(Profile(profile_id="u_2", display_name="Bob"))
        user = UserAccount(
            user_id="u_2",
            email="bob@example.com",
            display_name="Bob",
            password_hash="hash",
            profile_id="u_2",
            is_active=True,
            email_verified=False,
        )
        db.add(user)
        db.commit()

        _, delivery, sent = enqueue_and_try_send_verification(db, user=user, cfg=cfg, http_client=client)
        assert sent is True
        assert delivery.status == "sent"
        assert delivery.provider_message_id == "re_msg_999"
        assert "idempotency-key" in {k.lower() for k in captured_headers}

        # Honest status check
        st = get_email_provider_status(db, cfg=cfg)
        assert st["status"] == "configured"
        assert st["verification_required"] is True

        # Webhook signature verification (unsigned rejected, valid Svix HMAC accepted)
        now_ts = int(time.time())
        body = json.dumps({"type": "email.delivered", "data": {"email_id": "re_msg_999"}}).encode("utf-8")
        assert (
            verify_resend_webhook_signature(
                raw_body=body,
                svix_id="msg_1",
                svix_timestamp=str(now_ts),
                svix_signature="",
                webhook_secret=cfg.resend_webhook_secret,
                now_ts=now_ts,
            )
            is False
        )
        key_bytes = b"0123456789abcdef0123456789abcdef"
        sig = base64.b64encode(hmac.new(key_bytes, f"msg_1.{now_ts}.".encode("utf-8") + body, hashlib.sha256).digest()).decode("ascii")
        assert (
            verify_resend_webhook_signature(
                raw_body=body,
                svix_id="msg_1",
                svix_timestamp=str(now_ts),
                svix_signature=f"v1,{sig}",
                webhook_secret=cfg.resend_webhook_secret,
                now_ts=now_ts,
            )
            is True
        )

        wh_res = process_resend_webhook_event(db, json.loads(body.decode("utf-8")))
        assert wh_res["processed"] is True and wh_res["status"] == "delivered"

        # Templates include HTML & plain-text alternatives
        t1 = render_account_verification_email(display_name="Bob", verify_url="https://codedna.example/verify?token=x", ttl_minutes=60)
        t2 = render_verification_reminder_email(display_name="Bob", verify_url="https://codedna.example/verify?token=x", ttl_minutes=60)
        t3 = render_verification_confirmed_email(display_name="Bob", app_url="https://codedna.example")
        for tpl in (t1, t2, t3):
            assert tpl.html_body and tpl.text_body and "CodeDNA" in tpl.text_body
