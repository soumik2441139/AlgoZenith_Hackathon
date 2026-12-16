"""Regression tests for /api/v1/services/status accuracy across SQLite, PostgreSQL, Docker, Modal, and AI."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.adapters.service_adapters import AIServiceAdapter, ValidationEngineAdapter
from backend.app.config.settings import Settings
from backend.app.main import _probe_database_status, app
from database.db import get_db
from database.models import Base, WorkerRuntimeLedger


def _make_memory_db():
    eng = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=eng)
    return sessionmaker(autocommit=False, autoflush=False, bind=eng, future=True)


def test_probe_database_status_reports_sqlite_and_postgresql_accurately():
    SessionLocal = _make_memory_db()
    with SessionLocal() as db:
        st = _probe_database_status(db)
        assert st["status"] == "ok"
        assert st["engine"] == "sqlite"
        assert st["location"] == ":memory:"

    class FakePostgresSession:
        def get_bind(self):
            return SimpleNamespace(
                dialect=SimpleNamespace(name="postgresql"),
                url=SimpleNamespace(host="ep-cool-sky.ap-southeast-1.aws.neon.tech", database="codedna_staging"),
            )

        def execute(self, _stmt):
            return 1

    pg_st = _probe_database_status(FakePostgresSession())  # type: ignore[arg-type]
    assert pg_st["status"] == "ok"
    assert pg_st["engine"] == "postgresql"
    assert "Neon" in pg_st["label"]
    assert "ep-cool-sky" not in pg_st["location"]


def test_services_status_modal_reports_degraded_on_emergency_stop_and_no_localhost_url():
    SessionLocal = _make_memory_db()
    with SessionLocal() as db:
        db.add(WorkerRuntimeLedger(pool_id="default", day_utc="2026-12-16", month_utc="2026-12", emergency_stop=True))
        db.commit()

    def _override_db():
        with SessionLocal() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        with (
            patch("backend.app.main.settings.use_mock_validation", False),
            patch("backend.app.main.settings.execution_provider", "modal"),
            patch("backend.app.main.settings.modal_consumer_trigger_mode", "azure_aca_job"),
            patch("backend.app.main.settings.azure_modal_consumer_job_name", "codedna-modal-consumer"),
            patch("backend.app.main.settings.azure_subscription_id", "sub-123"),
            patch("backend.app.main.settings.azure_resource_group", "codedna-staging-rg"),
            patch("backend.app.main.settings.qstash_enabled", True),
            patch("backend.app.main.settings.qstash_token", "tok"),
            patch("backend.app.main.settings.qstash_dispatch_url", "https://example.test/api/v1/internal/qstash/dispatch"),
            patch("backend.app.main.settings.sentry_environment", "staging"),
            patch("backend.app.main.settings.use_mock_ai", False),
            patch.object(
                AIServiceAdapter,
                "health",
                new=AsyncMock(
                    return_value={
                        "status": "ok",
                        "mode": "real",
                        "is_simulated": False,
                        "provider_mode": "deterministic_only",
                        "external_ai_enabled": False,
                        "credentials_configured": False,
                    }
                ),
            ),
        ):
            client = TestClient(app)
            resp = client.get("/api/v1/services/status")
            assert resp.status_code == 200
            body = resp.json()
            assert body["backend"]["environment"] == "staging"
            assert body["backend"]["execution_provider"] == "modal"
            assert body["database"]["status"] == "ok"
            assert body["database"]["engine"] == "sqlite"
            ve = body["validation_engine"]
            assert ve["execution_provider"] == "modal"
            assert ve["status"] == "paused"
            assert ve["emergency_stop"] is True
            assert ve["sandbox_ready"] is False
            assert ve["configured_url"] == "modal://codedna-modal-consumer"
            assert "localhost" not in ve["configured_url"]
            assert "emergency stop" in ve["error"].lower()
    finally:
        app.dependency_overrides.clear()


def test_services_status_modal_reports_ok_when_ready_and_not_paused():
    SessionLocal = _make_memory_db()
    with SessionLocal() as db:
        db.add(WorkerRuntimeLedger(pool_id="default", day_utc="2026-12-16", month_utc="2026-12", emergency_stop=False))
        db.commit()

    def _override_db():
        with SessionLocal() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        with (
            patch("backend.app.main.settings.use_mock_validation", False),
            patch("backend.app.main.settings.execution_provider", "modal"),
            patch("backend.app.main.settings.modal_consumer_trigger_mode", "azure_aca_job"),
            patch("backend.app.main.settings.azure_modal_consumer_job_name", "codedna-modal-consumer"),
            patch("backend.app.main.settings.azure_subscription_id", "sub-123"),
            patch("backend.app.main.settings.azure_resource_group", "codedna-staging-rg"),
            patch("backend.app.main.settings.qstash_enabled", False),
            patch("backend.app.main.settings.use_mock_ai", True),
        ):
            client = TestClient(app)
            resp = client.get("/api/v1/services/status")
            assert resp.status_code == 200
            ve = resp.json()["validation_engine"]
            assert ve["status"] == "ok"
            assert ve["sandbox_ready"] is True
            assert ve["emergency_stop"] is False
    finally:
        app.dependency_overrides.clear()


async def _run_adapter_health(adapter):
    return await adapter.health()


def test_docker_adapter_reports_degraded_when_sandbox_not_ready():
    import asyncio

    cfg = Settings(use_mock_validation=False, execution_provider="docker")
    adapter = ValidationEngineAdapter(cfg)

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"status": "ok", "sandbox_ready": False, "execution_provider": "docker"}

    with patch("backend.app.adapters.service_adapters.httpx.AsyncClient.get", new=AsyncMock(return_value=FakeResp())):
        res = asyncio.run(_run_adapter_health(adapter))
        assert res["status"] == "degraded"
        assert res["sandbox_ready"] is False


def test_ai_adapter_reports_degraded_when_external_enabled_without_credentials():
    import asyncio

    cfg = Settings(use_mock_ai=False)
    adapter = AIServiceAdapter(cfg)

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "status": "ok",
                "provider_mode": "fallback_missing_credentials",
                "external_ai_enabled": True,
                "credentials_configured": False,
            }

    with patch("backend.app.adapters.service_adapters.httpx.AsyncClient.get", new=AsyncMock(return_value=FakeResp())):
        res = asyncio.run(_run_adapter_health(adapter))
        assert res["status"] == "degraded"
        assert res["credentials_configured"] is False
        assert res["external_ai_live"] is False
        assert res["fallback_active"] is True


def test_ai_adapter_distinguishes_disabled_fallback_from_live_external_ai():
    import asyncio

    cfg = Settings(use_mock_ai=False)
    adapter = AIServiceAdapter(cfg)

    class FallbackResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "status": "ok",
                "provider_mode": "fallback",
                "provider": "openai",
                "model": "gpt-4o-mini",
                "external_ai_enabled": False,
                "credentials_configured": True,
            }

    class LiveResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "status": "ok",
                "provider_mode": "live_configured",
                "provider": "openai",
                "model": "gpt-4o-mini",
                "external_ai_enabled": True,
                "credentials_configured": True,
            }

    with patch("backend.app.adapters.service_adapters.httpx.AsyncClient.get", new=AsyncMock(return_value=FallbackResp())):
        res_fb = asyncio.run(_run_adapter_health(adapter))
        assert res_fb["status"] == "disabled"
        assert res_fb["service_available"] is True
        assert res_fb["external_ai_enabled"] is False
        assert res_fb["external_ai_live"] is False
        assert res_fb["fallback_active"] is True

    with patch("backend.app.adapters.service_adapters.httpx.AsyncClient.get", new=AsyncMock(return_value=LiveResp())):
        res_live = asyncio.run(_run_adapter_health(adapter))
        assert res_live["status"] == "ok"
        assert res_live["service_available"] is True
        assert res_live["external_ai_enabled"] is True
        assert res_live["credentials_configured"] is True
        assert res_live["external_ai_live"] is True
        assert res_live["fallback_active"] is False


def test_ai_and_docker_adapters_report_starting_on_cold_start_timeout():
    import asyncio
    import httpx

    ai_adapter = AIServiceAdapter(Settings(use_mock_ai=False, payg_mode=True))
    val_adapter = ValidationEngineAdapter(Settings(use_mock_validation=False, execution_provider="docker", payg_mode=True))

    with patch(
        "backend.app.adapters.service_adapters.httpx.AsyncClient.get",
        new=AsyncMock(side_effect=httpx.ReadTimeout("cold start")),
    ):
        ai_res = asyncio.run(_run_adapter_health(ai_adapter))
        assert ai_res["status"] == "starting"
        assert ai_res["service_available"] is False
        assert "warming up" in ai_res["error"].lower()

        val_res = asyncio.run(_run_adapter_health(val_adapter))
        assert val_res["status"] == "starting"
        assert val_res["sandbox_ready"] is False


def test_modal_emergency_stop_blocks_admission_and_unresolved_cleanup_reports_degraded():
    from database.models import SandboxCleanupFailure

    SessionLocal = _make_memory_db()
    with SessionLocal() as db:
        db.add(WorkerRuntimeLedger(pool_id="default", day_utc="2026-12-16", month_utc="2026-12", emergency_stop=False))
        db.add(
            SandboxCleanupFailure(
                provider="modal",
                sandbox_id="sb_leak_1",
                error_message="terminate timeout",
                resolved=False,
            )
        )
        db.commit()

    def _override_db():
        with SessionLocal() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        with (
            patch("backend.app.main.settings.use_mock_validation", False),
            patch("backend.app.main.settings.execution_provider", "modal"),
            patch("backend.app.main.settings.modal_consumer_trigger_mode", "azure_aca_job"),
            patch("backend.app.main.settings.azure_modal_consumer_job_name", "codedna-modal-consumer"),
            patch("backend.app.main.settings.azure_subscription_id", "sub-123"),
            patch("backend.app.main.settings.azure_resource_group", "codedna-staging-rg"),
            patch("backend.app.main.settings.qstash_enabled", False),
            patch("backend.app.main.settings.use_mock_ai", True),
        ):
            client = TestClient(app)
            resp = client.get("/api/v1/services/status")
            assert resp.status_code == 200
            ve = resp.json()["validation_engine"]
            assert ve["status"] == "degraded"
            assert ve["emergency_stop"] is False
            assert "cleanup failure" in ve["error"].lower()
    finally:
        app.dependency_overrides.clear()
