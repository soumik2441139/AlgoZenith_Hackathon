"""Permanent regression tests for Phase 1 Production Foundation.

Covers:
  - Server-side authentication, session expiration, revocation, CSRF, rate limiting
  - Cross-user isolation, forged X-Profile-ID rejection, anonymous vs authenticated isolation
  - Validation integrity (incomplete/inconclusive Problem Setter verdicts, null score, failure recovery)
  - SQLite WAL + concurrent submissions without holding write locks across async awaits
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.app.adapters.service_adapters import ServiceUnavailableError
from backend.app.auth.security import AUTH_COOKIE_NAME, hash_session_token, rate_limiter
from backend.app.config.settings import settings
from backend.app.main import app
from backend.app.schemas.contracts import MutationReport, StructuredError
from database.db import create_db_engine, get_db, init_db
from database.models import UserSession, ValidationSession


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "foundation_test.db"
    test_engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(test_engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine, future=True)

    def _override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(settings, "use_mock_ai", True)
    monkeypatch.setattr(settings, "use_mock_validation", True)
    monkeypatch.setattr(settings, "cookie_secure", False)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    rate_limiter.reset()
    try:
        yield TestSession
    finally:
        app.dependency_overrides.clear()
        rate_limiter.reset()
        test_engine.dispose()


def _register(client: TestClient, email: str, name: str, password: str = "StrongPass!123") -> dict:
    r = client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": name, "password": password},
    )
    assert r.status_code == 201, r.text
    return r.json()


# --- 1. Security & Authorization Regression Tests ---


def test_user_a_data_is_isolated_from_user_b_and_forged_headers(isolated_env):
    client_a = TestClient(app)
    client_b = TestClient(app)

    user_a = _register(client_a, "alice@example.com", "Alice")
    _register(client_b, "bob@example.com", "Bob")

    # Alice creates a programmer validation session and a problem-setter session
    r_sess = client_a.post(
        "/api/v1/validation/sessions",
        json={
            "problem_id": "max-element-negative",
            "source_code": "#include <iostream>\nint main(){int n,x,mx=0;std::cin>>n;while(n--){std::cin>>x;if(x>mx)mx=x;}std::cout<<mx;}\n",
            "test_count": 5,
            "seed": 42,
        },
    )
    assert r_sess.status_code == 201, r_sess.text
    sid = r_sess.json()["session_id"]

    r_ps = client_a.post(
        "/api/v1/test-suites/evaluate",
        json={
            "problem_id": "max-element-negative",
            "mutants": [{"mutant_id": "m1", "name": "Zero init", "source_code": "int main(){return 0;}"}],
            "test_count": 5,
            "seed": 42,
        },
    )
    assert r_ps.status_code == 201
    ps_id = r_ps.json()["session_id"]

    # Bob cannot see Alice's history, mistakes, session, revalidate, or export — even with forged X-Profile-ID!
    forged = {"X-Profile-ID": user_a["user_id"]}
    assert client_b.get("/api/v1/history", headers=forged).json() == []
    assert client_b.get("/api/v1/mistakes", headers=forged).json() == []
    assert client_b.get(f"/api/v1/validation/sessions/{sid}", headers=forged).status_code == 404
    assert client_b.get(f"/api/v1/validation/sessions/{sid}/results", headers=forged).status_code == 404
    assert client_b.get(f"/api/v1/validation/sessions/{sid}/hints", headers=forged).status_code == 404
    assert (
        client_b.post(
            f"/api/v1/validation/sessions/{sid}/revalidate",
            headers=forged,
            json={"source_code": "int main(){return 0;}", "test_count": 5, "seed": 42},
        ).status_code
        == 404
    )
    assert client_b.get(f"/api/v1/test-suites/{ps_id}/export?format=json", headers=forged).status_code == 404


def test_anonymous_demo_is_isolated_from_authenticated_accounts(isolated_env):
    anon_1 = TestClient(app)
    anon_2 = TestClient(app)

    r1 = anon_1.post(
        "/api/v1/validation/sessions",
        json={
            "problem_id": "max-element-negative",
            "source_code": "#include <iostream>\nint main(){int n,x,mx=0;std::cin>>n;while(n--){std::cin>>x;if(x>mx)mx=x;}std::cout<<mx;}\n",
            "test_count": 5,
            "seed": 42,
        },
    )
    assert r1.status_code == 201
    anon_sid = r1.json()["session_id"]

    # Second anonymous visitor cannot see first anonymous visitor's session
    assert anon_2.get(f"/api/v1/validation/sessions/{anon_sid}").status_code == 404
    assert anon_2.get("/api/v1/history").json() == []

    # Newly registered account does NOT inherit anonymous visitor's history
    _register(anon_1, "fresh@example.com", "Fresh User")
    assert anon_1.get("/api/v1/history").json() == []
    assert anon_1.get(f"/api/v1/validation/sessions/{anon_sid}").status_code == 404


def test_expired_and_logged_out_sessions_are_rejected(isolated_env):
    TestSession = isolated_env
    client = TestClient(app)
    _register(client, "expire@example.com", "Expire User")
    raw_token = client.cookies.get(AUTH_COOKIE_NAME)
    assert raw_token

    # Force expiration in DB
    with TestSession() as db:
        rec = db.query(UserSession).filter(UserSession.token_hash == hash_session_token(raw_token)).first()
        assert rec is not None
        rec.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()

    assert client.get("/api/v1/auth/me").status_code == 401

    # Re-login, verify works, then logout and verify token is rejected
    r_login = client.post("/api/v1/auth/login", json={"email": "expire@example.com", "password": "StrongPass!123"})
    assert r_login.status_code == 200
    token_2 = client.cookies.get(AUTH_COOKIE_NAME)
    assert client.post("/api/v1/auth/logout").status_code == 200

    # Replay revoked cookie -> 401
    client.cookies.set(AUTH_COOKIE_NAME, token_2)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_csrf_origin_mismatch_and_auth_rate_limiting(isolated_env):
    client = TestClient(app)
    r_csrf = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://evil.attacker.example"},
        json={"email": "a@example.com", "password": "wrongpassword"},
    )
    assert r_csrf.status_code == 403

    # Exceed 20 auth requests within 60s -> 429
    statuses = [
        client.post("/api/v1/auth/login", json={"email": "nobody@example.com", "password": "bad"}).status_code
        for _ in range(21)
    ]
    assert statuses[-1] == 429


def test_problem_creation_requires_auth_and_parent_submission_is_scoped(isolated_env):
    anon = TestClient(app)
    r_unauth = anon.post(
        "/api/v1/problems",
        json={
            "problem_id": "unauth-prob",
            "title": "Unauth Problem",
            "statement": "Test statement with sufficient length",
            "input_format": "Integer N",
            "output_format": "Integer",
            "reference_solution": "int main(){return 0;}",
        },
    )
    assert r_unauth.status_code == 401

    client_a = TestClient(app)
    client_b = TestClient(app)
    _register(client_a, "owner@example.com", "Owner")
    _register(client_b, "other@example.com", "Other")

    r_sess = client_a.post(
        "/api/v1/validation/sessions",
        json={
            "problem_id": "max-element-negative",
            "source_code": "#include <iostream>\nint main(){return 0;}\n",
            "test_count": 5,
            "seed": 42,
        },
    )
    assert r_sess.status_code == 201
    sub_id = r_sess.json()["submission_id"]

    # User B cannot link to User A's submission via parent_submission_id
    r_idor = client_b.post(
        "/api/v1/validation/sessions",
        json={
            "problem_id": "max-element-negative",
            "source_code": "#include <iostream>\nint main(){return 0;}\n",
            "parent_submission_id": sub_id,
            "test_count": 5,
            "seed": 42,
        },
    )
    assert r_idor.status_code == 404


# --- 2. Validation Integrity Regression Tests ---


def test_problem_setter_incomplete_or_zero_conclusive_is_inconclusive_not_success(isolated_env, monkeypatch):
    from backend.app.adapters.service_adapters import ValidationEngineAdapter

    async def _fake_incomplete(self, **kwargs):
        return MutationReport(
            total_mutants=2,
            executable_mutants=2,
            compilation_invalid_mutants=0,
            detected_mutants=0,
            surviving_mutants=0,
            inconclusive_mutants=2,
            complete=False,
            mutation_detection_rate_available=False,
            mutation_detection_rate=None,
            tests_generated=5,
            tests_executed=0,
            mutants=[],
            matrix=[],
            diagnostics="Budget exhausted before conclusive mutant evaluation.",
            data_source="real",
            is_simulated=False,
        )

    monkeypatch.setattr(ValidationEngineAdapter, "evaluate_test_suite", _fake_incomplete)
    client = TestClient(app)
    _register(client, "setter@example.com", "Setter")

    r = client.post(
        "/api/v1/test-suites/evaluate",
        json={
            "problem_id": "max-element-negative",
            "mutants": [
                {"mutant_id": "m1", "name": "M1", "source_code": "int main(){return 0;}"},
                {"mutant_id": "m2", "name": "M2", "source_code": "int main(){return 1;}"},
            ],
            "test_count": 5,
            "seed": 42,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["verdict"] == "inconclusive"
    assert body["workflow_status"] == "partially_completed"
    assert body["mutation_report"]["complete"] is False
    assert body["mutation_report"]["inconclusive_mutants"] == 2
    assert body["mutation_report"]["mutation_detection_rate"] is None
    assert body["mutation_report"]["mutation_detection_rate_available"] is False

    # Dashboard summary must not crash when mutation_detection_rate is None
    dash = client.get("/api/v1/dashboard/summary")
    assert dash.status_code == 200
    assert dash.json()["avg_mutation_detection_rate"] is None


def test_interrupted_problem_setter_workflow_marks_session_failed(isolated_env, monkeypatch):
    TestSession = isolated_env
    from backend.app.adapters.service_adapters import ValidationEngineAdapter

    async def _fake_unavailable(self, **kwargs):
        raise ServiceUnavailableError(
            StructuredError(
                code="VALIDATION_ENGINE_UNAVAILABLE",
                message="Simulated engine outage",
                service="validation-engine",
                retryable=True,
            )
        )

    monkeypatch.setattr(ValidationEngineAdapter, "evaluate_test_suite", _fake_unavailable)
    client = TestClient(app)
    _register(client, "outage@example.com", "Outage User")

    r = client.post(
        "/api/v1/test-suites/evaluate",
        json={
            "problem_id": "max-element-negative",
            "mutants": [{"mutant_id": "m1", "name": "M1", "source_code": "int main(){return 0;}"}],
            "test_count": 5,
            "seed": 42,
        },
    )
    assert r.status_code == 503

    with TestSession() as db:
        sess = db.query(ValidationSession).filter(ValidationSession.mode == "problem_setter").first()
        assert sess is not None
        assert sess.workflow_status == "failed"
        assert sess.verdict == "infrastructure_failure"
        assert sess.completed_at is not None


# --- 3. Concurrency Regression Test ---


def test_concurrent_submissions_do_not_hold_sqlite_write_lock(isolated_env, monkeypatch):
    from backend.app.adapters.service_adapters import ValidationEngineAdapter

    orig_validate = ValidationEngineAdapter.validate_solution

    async def _slow_validate(self, *args, **kwargs):
        await asyncio.sleep(0.15)
        return await orig_validate(self, *args, **kwargs)

    monkeypatch.setattr(ValidationEngineAdapter, "validate_solution", _slow_validate)

    async def _run_two():
        import httpx

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c1, httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as c2:
            await c1.post("/api/v1/auth/register", json={"email": "c1@example.com", "display_name": "C1", "password": "StrongPass!123"})
            await c2.post("/api/v1/auth/register", json={"email": "c2@example.com", "display_name": "C2", "password": "StrongPass!123"})
            payload = {
                "problem_id": "max-element-negative",
                "source_code": "#include <iostream>\nint main(){int n,x,mx=0;std::cin>>n;while(n--){std::cin>>x;if(x>mx)mx=x;}std::cout<<mx;}\n",
                "test_count": 5,
                "seed": 42,
            }
            r1, r2 = await asyncio.gather(
                c1.post("/api/v1/validation/sessions", json=payload),
                c2.post("/api/v1/validation/sessions", json=payload),
            )
            assert r1.status_code == 201, r1.text
            assert r2.status_code == 201, r2.text

    asyncio.run(_run_two())


def test_zero_executable_mutants_is_inconclusive_not_success(isolated_env, monkeypatch):
    from backend.app.adapters.service_adapters import ValidationEngineAdapter

    async def _fake_all_compile_invalid(self, **kwargs):
        return MutationReport(
            total_mutants=2,
            executable_mutants=0,
            compilation_invalid_mutants=2,
            detected_mutants=0,
            surviving_mutants=0,
            inconclusive_mutants=0,
            complete=True,
            mutation_detection_rate_available=False,
            mutation_detection_rate=None,
            tests_requested=10,
            tests_generated=10,
            tests_executed=10,
            mutants=[],
            matrix=[],
            diagnostics="All submitted mutants failed to compile.",
            data_source="real",
            is_simulated=False,
        )

    monkeypatch.setattr(ValidationEngineAdapter, "evaluate_test_suite", _fake_all_compile_invalid)
    client = TestClient(app)
    _register(client, "zeroexec@example.com", "Zero Exec")

    r = client.post(
        "/api/v1/test-suites/evaluate",
        json={
            "problem_id": "max-element-negative",
            "mutants": [
                {"mutant_id": "m1", "name": "Bad 1", "source_code": "#error bad1"},
                {"mutant_id": "m2", "name": "Bad 2", "source_code": "#error bad2"},
            ],
            "test_count": 10,
            "seed": 42,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["verdict"] == "inconclusive"
    assert body["mutation_report"]["executable_mutants"] == 0
    assert body["mutation_report"]["mutation_detection_rate"] is None
    assert body["mutation_report"]["mutation_detection_rate_available"] is False
    assert body["summary_metrics"]["tests_requested"] == 10
    assert body["summary_metrics"]["tests_generated"] == 10


def test_authoritative_test_count_cap_and_separate_counts(isolated_env):
    client = TestClient(app)
    caps = client.get("/api/v1/capabilities").json()
    assert caps["test_count_range"]["max"] == 32

    # Exceeding authoritative cap (32) must fail validation with HTTP 422
    r_over = client.post(
        "/api/v1/validation/sessions",
        json={
            "problem_id": "max-element-negative",
            "source_code": "#include <iostream>\nint main(){return 0;}\n",
            "test_count": 33,
            "seed": 42,
        },
    )
    assert r_over.status_code == 422

    # Within cap reports requested, generated, and executed separately
    r_ok = client.post(
        "/api/v1/validation/sessions",
        json={
            "problem_id": "max-element-negative",
            "source_code": "#include <iostream>\nint main(){return 0;}\n",
            "test_count": 12,
            "seed": 42,
        },
    )
    assert r_ok.status_code == 201
    sm = r_ok.json()["summary_metrics"]
    assert sm["tests_requested"] == 12
    assert "tests_generated" in sm and "tests_executed" in sm
