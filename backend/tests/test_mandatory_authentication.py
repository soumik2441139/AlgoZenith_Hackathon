"""Default-deny product access and server-side session regression tests."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from backend.app.auth.security import AUTH_COOKIE_NAME, ANON_COOKIE_NAME, create_server_session, require_verified_user
from backend.app.config.settings import settings
from backend.app.main import app, lifespan
from database.db import create_db_engine, get_db, init_db
from database.models import AsyncValidationJob, Profile, UsageQuotaRecord, UserAccount, UserSession


PUBLIC_API_PREFIXES = ("/api/v1/auth/", "/api/v1/internal/", "/api/v1/webhooks/")


def test_every_product_route_declares_auth_dependency():
    """A newly added product route fails CI until it is explicitly classified and protected."""
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/v1/"):
            continue
        if route.path == "/api/v1/health" or route.path.startswith(PUBLIC_API_PREFIXES):
            continue
        assert any(dep.call is require_verified_user for dep in route.dependant.dependencies), route.path


@pytest.fixture
def strict_client(tmp_path, monkeypatch):
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'strict-auth.db').as_posix()}")
    init_db(engine)
    sessions = sessionmaker(bind=engine, future=True)

    def override_db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(settings, "allow_anonymous_demo", False)
    monkeypatch.setattr(settings, "cookie_secure", True)
    monkeypatch.setattr(settings, "email_verification_required", True)
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    try:
        yield TestClient(app, base_url="https://testserver"), sessions
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _account_session(sessions, *, verified=True, anonymous=False):
    with sessions() as db:
        profile_id = f"strict_{'guest' if anonymous else 'user'}_{datetime.now(timezone.utc).timestamp()}"
        db.add(Profile(profile_id=profile_id, display_name="Strict Auth Test", preferences={}))
        db.flush()
        user_id = None
        if not anonymous:
            user_id = f"u_{profile_id}"
            db.add(UserAccount(user_id=user_id, email=f"{user_id}@example.invalid",
                               display_name="Strict Auth Test", password_hash="unused",
                               profile_id=profile_id, is_active=True, email_verified=verified))
        db.commit()
        rec, token = create_server_session(db, profile_id=profile_id, user_id=user_id,
                                           is_anonymous=anonymous, ttl_hours=1)
        return rec.session_id, token


def test_anonymous_forged_guest_and_unverified_sessions_cannot_read_or_submit(strict_client):
    client, sessions = strict_client
    for path in ("/api/v1/problems", "/api/v1/problems/nonexistent", "/api/v1/capabilities",
                 "/api/v1/services/status", "/api/v1/history", "/api/v1/integrations/status"):
        assert client.get(path).status_code == 401, path
    payload = {"problem_id": "nonexistent", "source_code": "int main(){return 0;}",
               "test_count": 5, "seed": 42}
    assert client.post("/api/v1/jobs/validation", json=payload).status_code == 401
    assert client.post("/api/v1/jobs/test-suites", json={}).status_code == 401
    assert client.post("/api/v1/validation/sessions", json=payload).status_code == 401
    assert client.post("/api/v1/test-suites/evaluate", json={}).status_code == 401
    assert client.post("/api/v1/problems", json={}).status_code == 401
    assert client.get("/api/v1/problems", headers={"Cookie": f"{AUTH_COOKIE_NAME}=forged-session-token"}).status_code == 401
    assert client.get("/api/v1/problems", headers={"X-Profile-ID": "admin", "X-User-ID": "admin"}).status_code == 401
    _, guest_token = _account_session(sessions, anonymous=True)
    assert client.get("/api/v1/problems", headers={"Cookie": f"{ANON_COOKIE_NAME}={guest_token}"}).status_code == 401
    _, unverified_token = _account_session(sessions, verified=False)
    assert client.get("/api/v1/problems", headers={"Cookie": f"{AUTH_COOKIE_NAME}={unverified_token}"}).status_code == 403
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(AsyncValidationJob)) == 0
        assert db.scalar(select(func.count()).select_from(UsageQuotaRecord)) == 0


def test_inactive_account_and_public_health(strict_client):
    client, sessions = strict_client
    _, token = _account_session(sessions)
    with sessions() as db:
        user = db.scalar(select(UserAccount).where(UserAccount.email.like("u_strict_user_%")))
        user.is_active = False
        db.commit()
    assert client.get("/api/v1/problems", headers={"Cookie": f"{AUTH_COOKIE_NAME}={token}"}).status_code == 401
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert "use_mock_ai" not in health.json()
    assert "use_mock_validation" not in health.json()


def test_staging_startup_rejects_auth_downgrade(monkeypatch):
    monkeypatch.setattr(settings, "sentry_environment", "staging")
    monkeypatch.setattr(settings, "cookie_secure", True)
    monkeypatch.setattr(settings, "email_verification_required", False)
    monkeypatch.setattr(settings, "allow_anonymous_demo", False)

    async def start():
        async with lifespan(app):
            pass

    with pytest.raises(RuntimeError, match="Secure deployment requires"):
        asyncio.run(start())


def test_verified_session_csrf_logout_and_revocation(strict_client):
    client, sessions = strict_client
    session_id, token = _account_session(sessions)
    cookie = {"Cookie": f"{AUTH_COOKIE_NAME}={token}"}
    assert client.get("/api/v1/problems", headers=cookie).status_code == 200
    assert client.post("/api/v1/auth/logout", headers=cookie).status_code == 403
    assert client.post("/api/v1/auth/logout", headers={**cookie, "Origin": "https://testserver"}).status_code == 200
    assert client.get("/api/v1/problems", headers=cookie).status_code == 401
    with sessions() as db:
        session = db.get(UserSession, session_id)
        assert session.revoked_at is not None


def test_expired_session_rejected(strict_client):
    client, sessions = strict_client
    session_id, token = _account_session(sessions)
    with sessions() as db:
        session = db.get(UserSession, session_id)
        session.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert client.get("/api/v1/problems", headers={"Cookie": f"{AUTH_COOKIE_NAME}={token}"}).status_code == 401
