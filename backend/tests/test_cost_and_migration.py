"""Regression tests for execution cost controls, pagination, and SQLite backup/migration rehearsal."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.app.auth.security import rate_limiter
from backend.app.config.settings import settings
from backend.app.main import app
from database.db import DEFAULT_PROFILE_ID, create_db_engine, get_db, init_db
from database.models import ValidationSession
from scripts.db_backup_and_migrate import backup_sqlite_online, migrate_database


@pytest.fixture()
def cost_test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "cost_source.db"
    eng = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(eng)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=eng, future=True)

    def _override():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    monkeypatch.setattr(settings, "use_mock_ai", True)
    monkeypatch.setattr(settings, "use_mock_validation", True)
    monkeypatch.setattr(settings, "cookie_secure", False)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "max_user_daily_validations", 2)
    monkeypatch.setattr(settings, "max_daily_validations", 10)
    rate_limiter.reset()
    try:
        yield db_file, TestSession
    finally:
        app.dependency_overrides.clear()
        rate_limiter.reset()
        eng.dispose()


def test_daily_validation_quota_and_history_pagination(cost_test_env):
    client = TestClient(app)
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"email": "quota@example.com", "display_name": "Quota User", "password": "StrongPass!123"},
    )
    assert r_reg.status_code == 201

    payload = {
        "problem_id": "max-element-negative",
        "source_code": "#include <iostream>\nint main(){return 0;}\n",
        "test_count": 5,
        "seed": 42,
    }
    assert client.post("/api/v1/validation/sessions", json=payload).status_code == 201
    assert client.post("/api/v1/validation/sessions", json=payload).status_code == 201
    # 3rd request exceeds max_user_daily_validations=2 -> HTTP 429
    r_over = client.post("/api/v1/validation/sessions", json=payload)
    assert r_over.status_code == 429

    # History pagination works with limit & offset
    page_1 = client.get("/api/v1/history?limit=1&offset=0").json()
    page_2 = client.get("/api/v1/history?limit=1&offset=1").json()
    assert len(page_1) == 1
    assert len(page_2) == 1
    assert page_1[0]["session_id"] != page_2[0]["session_id"]


def test_persistent_quota_survives_restart_and_blocks_anonymous_cookie_churn(cost_test_env, monkeypatch):
    monkeypatch.setattr(settings, "max_anon_ip_daily_validations", 2)
    payload = {
        "problem_id": "max-element-negative",
        "source_code": "#include <iostream>\nint main(){return 0;}\n",
        "test_count": 5,
        "seed": 42,
    }
    # Three brand-new anonymous browser clients from the same IP cannot bypass daily anon IP cap
    assert TestClient(app).post("/api/v1/validation/sessions", json=payload).status_code == 201
    # Simulate process restart by resetting in-memory rate_limiter
    rate_limiter.reset()
    assert TestClient(app).post("/api/v1/validation/sessions", json=payload).status_code == 201
    rate_limiter.reset()
    # 3rd fresh anonymous session from same IP is STILL blocked (429) by DB-persisted quota!
    assert TestClient(app).post("/api/v1/validation/sessions", json=payload).status_code == 429


def test_sqlite_online_backup_and_idempotent_migration_rehearsal(cost_test_env, tmp_path: Path):
    source_db, TestSession = cost_test_env
    client = TestClient(app)
    assert (
        client.post(
            "/api/v1/auth/register",
            json={"email": "mig@example.com", "display_name": "Mig User", "password": "StrongPass!123"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/v1/validation/sessions",
            json={
                "problem_id": "max-element-negative",
                "source_code": "#include <iostream>\nint main(){return 0;}\n",
                "test_count": 5,
                "seed": 42,
            },
        ).status_code
        == 201
    )

    # 1. Online backup
    backup_file = tmp_path / "backups" / "codedna_backup.db"
    bak = backup_sqlite_online(source_db, backup_file)
    assert bak["status"] == "ok"
    assert bak["bytes"] > 0

    # 2. Migrate from backup -> fresh target DB
    target_db = tmp_path / "target_migrated.db"
    report_1 = migrate_database(f"sqlite:///{backup_file.as_posix()}", f"sqlite:///{target_db.as_posix()}")
    assert report_1["verified"] is True
    assert report_1["tables"]["user_accounts"]["inserted"] == 1
    assert report_1["tables"]["validation_sessions"]["inserted"] == 1
    assert report_1["tables"]["problems"]["inserted"] >= 5

    # 3. Re-running migration is strictly idempotent (zero duplicates)
    report_2 = migrate_database(f"sqlite:///{backup_file.as_posix()}", f"sqlite:///{target_db.as_posix()}")
    assert report_2["verified"] is True
    assert report_2["tables"]["user_accounts"]["inserted"] == 0
    assert report_2["tables"]["validation_sessions"]["inserted"] == 0
    assert report_2["tables"]["validation_sessions"]["skipped_existing"] == 1

    # 4. Verify migrated target DB preserves ownership and never reassigns legacy DEFAULT_PROFILE_ID
    target_eng = create_db_engine(f"sqlite:///{target_db.as_posix()}")
    try:
        TargetSession = sessionmaker(bind=target_eng, future=True)
        with TargetSession() as db:
            sessions = db.query(ValidationSession).all()
            assert len(sessions) == 1
            assert sessions[0].profile_id != DEFAULT_PROFILE_ID
    finally:
        target_eng.dispose()


def test_alembic_upgrade_head_creates_all_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect as sa_inspect

    alembic_db = tmp_path / "alembic_rehearsal.db"
    db_url = f"sqlite:///{alembic_db.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")

    eng = create_db_engine(db_url)
    try:
        tables = set(sa_inspect(eng).get_table_names())
        assert {
            "profiles",
            "user_accounts",
            "user_sessions",
            "problems",
            "submissions",
            "validation_sessions",
            "mutation_reports",
            "alembic_version",
        } <= tables
    finally:
        eng.dispose()
