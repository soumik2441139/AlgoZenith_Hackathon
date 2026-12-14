"""Regression tests covering all 14 required Pay-As-You-Go async job & worker lifecycle scenarios.

NOTE: These tests use a controlled in-memory Azure VM control-plane double and isolated SQLite DB.
They certify application control flow, idempotency, leasing, isolation, and budget fail-closed behavior,
NOT live Azure Managed Identity or Azure VM control-plane execution.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.app.auth.security import rate_limiter
from backend.app.config.settings import settings
from backend.app.main import app
from backend.app.orchestration.job_queue import claim_next_job, recover_expired_leases
from backend.app.orchestration.worker_controller import WorkerLifecycleController
from database.db import create_db_engine, get_db, init_db
from database.models import AsyncValidationJob, WorkerRuntimeLedger
from scripts.payg_cost_model import (
    build_idle_window_sensitivity,
    build_runtime_tier_table,
    build_workload_scenarios,
)


class _FakeAzureVMControlPlane:
    def __init__(self, initial_state: str = "deallocated") -> None:
        self.state = initial_state
        self.sandbox_ready = initial_state == "running"
        self.start_calls = 0
        self.deallocate_calls = 0
        self.fail_start = False
        self.fail_deallocate = False
        self.stick_on_deallocate = False

    def get_power_state(self) -> str:
        return self.state

    def start_vm(self) -> None:
        self.start_calls += 1
        if self.fail_start:
            raise RuntimeError("Simulated Azure VM start failure")
        self.state = "starting"

    def mark_running_and_ready(self) -> None:
        self.state = "running"
        self.sandbox_ready = True

    def deallocate_vm(self) -> None:
        self.deallocate_calls += 1
        if self.fail_deallocate:
            raise RuntimeError("Simulated Azure VM deallocate failure")
        if not self.stick_on_deallocate:
            self.state = "deallocated"
            self.sandbox_ready = False

    def is_sandbox_ready(self) -> bool:
        return self.sandbox_ready


@pytest.fixture()
def payg_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "payg_test.db"
    eng = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(eng)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=eng, future=True)

    def _override():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    cp = _FakeAzureVMControlPlane(initial_state="deallocated")
    ctrl = WorkerLifecycleController(control_plane=cp, cfg=settings)

    app.dependency_overrides[get_db] = _override
    app.state.worker_controller = ctrl
    monkeypatch.setattr(settings, "cookie_secure", False)
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    monkeypatch.setattr(settings, "worker_shared_secret", "test-worker-secret-token")
    monkeypatch.setattr(settings, "worker_idle_shutdown_seconds", 300)
    monkeypatch.setattr(settings, "worker_max_daily_runtime_seconds", 7200)
    monkeypatch.setattr(settings, "worker_max_monthly_runtime_seconds", 198000)
    monkeypatch.setattr(settings, "async_job_lease_seconds", 60)
    monkeypatch.setattr(settings, "async_job_max_attempts", 2)
    rate_limiter.reset()
    try:
        yield db_file, TestSession, cp, ctrl
    finally:
        app.dependency_overrides.clear()
        if hasattr(app.state, "worker_controller"):
            delattr(app.state, "worker_controller")
        rate_limiter.reset()
        eng.dispose()


def _register(client: TestClient, email: str) -> None:
    r = client.post(
        "/api/v1/auth/register",
        json={"email": email, "display_name": email.split("@")[0], "password": "StrongPass!123"},
    )
    assert r.status_code == 201


def _sub_payload() -> dict:
    return {
        "problem_id": "max-element-negative",
        "source_code": "#include <iostream>\nint main(){return 0;}\n",
        "test_count": 10,
        "seed": 42,
    }


def test_1_2_3_cold_start_concurrent_dedup_and_warm_reuse(payg_env):
    """Scenarios 1, 2, 3: First cold start, multiple simultaneous submissions (no duplicate VM start), and warm reuse."""
    _, _, cp, _ = payg_env
    client = TestClient(app)
    _register(client, "cold@example.com")

    # 1. First submission while worker is deallocated
    r1 = client.post("/api/v1/jobs/validation", json=_sub_payload())
    assert r1.status_code == 202
    assert r1.json()["status"] == "starting_worker"
    assert cp.start_calls == 1

    # 2. Second simultaneous cold-start submission while VM is starting -> MUST NOT trigger duplicate VM start
    r2 = client.post("/api/v1/jobs/validation", json=_sub_payload())
    assert r2.status_code == 202
    assert r2.json()["status"] == "queued"
    assert cp.start_calls == 1

    # Worker not sandbox-ready yet -> claim must return None
    c_early = client.post(
        "/api/v1/internal/worker/claim",
        headers={"X-Worker-Token": "test-worker-secret-token"},
        json={"worker_id": "vm-1"},
    )
    assert c_early.status_code == 200
    assert c_early.json()["job"] is None

    # 3. Worker becomes warm & sandbox_ready -> third submission reuses warm worker without starting again
    cp.mark_running_and_ready()
    r3 = client.post("/api/v1/jobs/validation", json=_sub_payload())
    assert r3.status_code == 202
    assert cp.start_calls == 1

    c1 = client.post(
        "/api/v1/internal/worker/claim",
        headers={"X-Worker-Token": "test-worker-secret-token"},
        json={"worker_id": "vm-1"},
    )
    assert c1.status_code == 200
    assert c1.json()["job"]["job_id"] == r1.json()["job_id"]


def test_4_14_backend_restart_preserves_queued_and_completed_results(payg_env):
    """Scenarios 4 & 14: Queued jobs and completed results survive backend/controller restart."""
    db_file, TestSession, cp, _ = payg_env
    client1 = TestClient(app)
    _register(client1, "restart@example.com")

    r_sub = client1.post("/api/v1/jobs/validation", json=_sub_payload())
    assert r_sub.status_code == 202
    job_id = r_sub.json()["job_id"]

    # Simulate backend restart: fresh controller + fresh DB session
    cp.mark_running_and_ready()
    app.state.worker_controller = WorkerLifecycleController(control_plane=cp, cfg=settings)

    claim = client1.post(
        "/api/v1/internal/worker/claim",
        headers={"X-Worker-Token": "test-worker-secret-token"},
        json={"worker_id": "vm-restarted"},
    )
    assert claim.json()["job"]["job_id"] == job_id

    comp = client1.post(
        f"/api/v1/internal/worker/complete/{job_id}",
        headers={"X-Worker-Token": "test-worker-secret-token"},
        json={
            "worker_id": "vm-restarted",
            "lease_token": claim.json()["job"]["lease_token"],
            "status": "completed",
            "result_summary": {"verdict": "verified_failure_found", "tests_executed": 10},
            "elapsed_seconds": 18,
        },
    )
    assert comp.status_code == 200

    # Verify persistence via fresh SQLAlchemy engine/session
    eng2 = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    S2 = sessionmaker(bind=eng2, future=True)
    with S2() as db2:
        row = db2.get(AsyncValidationJob, job_id)
        assert row is not None
        assert row.status == "completed"
        assert row.result_summary["verdict"] == "verified_failure_found"
    eng2.dispose()


def test_5_6_worker_crash_expired_lease_recovery_and_max_attempts(payg_env):
    """Scenarios 5 & 6: Worker crash / expired lease requeues attempt 1 and fails permanently after attempt 2."""
    _, TestSession, cp, ctrl = payg_env
    client = TestClient(app)
    _register(client, "crash@example.com")

    cp.mark_running_and_ready()
    r = client.post("/api/v1/jobs/validation", json=_sub_payload())
    job_id = r.json()["job_id"]

    with TestSession() as db:
        t0 = datetime.now(timezone.utc)
        j1 = claim_next_job(db, worker_id="vm-crashed", controller=ctrl, cfg=settings, now=t0)
        assert j1 is not None and j1.attempts == 1 and j1.status == "running"

        # Worker crashes; lease expires -> recovered back to queued
        recovered = recover_expired_leases(db, now=t0 + timedelta(seconds=120))
        assert job_id in recovered
        assert db.get(AsyncValidationJob, job_id).status == "queued"

        # Second worker claims attempt 2 and also crashes -> permanently failed
        j2 = claim_next_job(db, worker_id="vm-crashed-2", controller=ctrl, cfg=settings, now=t0 + timedelta(seconds=125))
        assert j2 is not None and j2.attempts == 2
        recovered2 = recover_expired_leases(db, now=t0 + timedelta(seconds=300))
        assert job_id in recovered2
        final_row = db.get(AsyncValidationJob, job_id)
        assert final_row.status == "failed"
        assert final_row.error["code"] == "WORKER_LEASE_EXHAUSTED"


def test_7_duplicate_submission_idempotency(payg_env):
    """Scenario 7: Duplicate submissions with same Idempotency-Key return the same job without duplicating."""
    _, _, _, _ = payg_env
    client = TestClient(app)
    _register(client, "idem@example.com")

    r1 = client.post("/api/v1/jobs/validation", json=_sub_payload(), headers={"Idempotency-Key": "sub-key-123"})
    r2 = client.post("/api/v1/jobs/validation", json=_sub_payload(), headers={"Idempotency-Key": "sub-key-123"})
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json()["job_id"] == r2.json()["job_id"]


def test_8_budget_exhaustion_fails_closed(payg_env, monkeypatch: pytest.MonkeyPatch):
    """Scenario 8: Worker runtime budget exhaustion blocks new job admission with 503."""
    _, TestSession, cp, _ = payg_env
    client = TestClient(app)
    _register(client, "budget@example.com")
    monkeypatch.setattr(settings, "worker_max_daily_runtime_seconds", 100)

    r = client.post("/api/v1/jobs/validation", json=_sub_payload())
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "WORKER_BUDGET_EXHAUSTED"
    assert cp.start_calls == 0


def test_9_10_failed_vm_startup_and_failed_deallocation(payg_env):
    """Scenarios 9 & 10: Failed VM startup marks job failed; failed deallocation never claims deallocated."""
    _, TestSession, cp, ctrl = payg_env
    client = TestClient(app)
    _register(client, "vmfail@example.com")

    # 9. Failed VM startup
    cp.fail_start = True
    r = client.post("/api/v1/jobs/validation", json=_sub_payload())
    assert r.status_code == 202
    assert r.json()["status"] == "failed"
    assert r.json()["error"]["code"] == "WORKER_STARTUP_FAILED"

    # 10. Failed VM deallocation (VM sticks in running state)
    cp.fail_start = False
    cp.mark_running_and_ready()
    cp.stick_on_deallocate = True
    with TestSession() as db:
        ledger = db.get(WorkerRuntimeLedger, "default")
        if ledger:
            ledger.last_activity_at = datetime.now(timezone.utc) - timedelta(seconds=600)
            db.commit()
        decision = ctrl.evaluate_idle_shutdown(db)
        assert decision.action == "failed"
        assert decision.vm_state == "running"


def test_11_12_idle_shutdown_blocked_by_active_jobs_and_runs_when_empty(payg_env):
    """Scenarios 11 & 12: Shutdown blocked while jobs remain; deallocates & verifies when queue empty."""
    _, TestSession, cp, ctrl = payg_env
    client = TestClient(app)
    _register(client, "idle@example.com")

    cp.mark_running_and_ready()
    r = client.post("/api/v1/jobs/validation", json=_sub_payload())
    job_id = r.json()["job_id"]

    with TestSession() as db:
        # 12. Active job blocks shutdown even if idle window elapsed
        d_blocked = ctrl.evaluate_idle_shutdown(db, now=datetime.now(timezone.utc) + timedelta(seconds=900))
        assert d_blocked.action == "blocked_active_jobs"
        assert cp.deallocate_calls == 0

    # Cancel queued job -> queue now empty
    r_cancel = client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["status"] == "cancelled"

    with TestSession() as db:
        # 11. Empty queue + idle window expired -> deallocates & verifies deallocated
        d_stop = ctrl.evaluate_idle_shutdown(db, now=datetime.now(timezone.utc) + timedelta(seconds=900))
        assert d_stop.action == "deallocated"
        assert d_stop.vm_state == "deallocated"
        assert cp.deallocate_calls == 1


def test_13_cross_user_job_isolation_and_worker_auth(payg_env):
    """Scenario 13: User B cannot read or cancel User A's job; worker endpoints reject missing/bad tokens."""
    client_a = TestClient(app)
    client_b = TestClient(app)
    _register(client_a, "alice_job@example.com")
    _register(client_b, "bob_job@example.com")

    r_a = client_a.post("/api/v1/jobs/validation", json=_sub_payload())
    assert r_a.status_code == 202
    job_id = r_a.json()["job_id"]

    # User B cannot read or cancel User A's job
    assert client_b.get(f"/api/v1/jobs/{job_id}").status_code == 404
    assert client_b.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 404

    # Unauthenticated worker claim rejected
    assert client_b.post("/api/v1/internal/worker/claim", json={"worker_id": "evil"}).status_code == 401
    assert (
        client_b.post(
            "/api/v1/internal/worker/claim",
            headers={"X-Worker-Token": "wrong-token"},
            json={"worker_id": "evil"},
        ).status_code
        == 401
    )


def test_payg_workload_cost_model_invariants():
    """Verify PAYG workload scenarios, runtime tiers, and idle-window sensitivity compute cleanly."""
    workloads = build_workload_scenarios(worker_sku="Standard_B2ats_v2", idle_window_minutes=5)
    assert len(workloads) == 5
    # Idle through Growing (1,000 subs/mo) must fit <= ₹450 during 12m student promo
    for w in workloads[:4]:
        assert w.meets_450_student_12m is True
    # PostgreSQL post-12m ALWAYS exceeds ₹500 (documented architectural blocker!)
    for w in workloads:
        assert w.post_promo_pg_incl_gst_inr > 2000.0
    tiers = build_runtime_tier_table()
    assert [t["worker_hours_mo"] for t in tiers] == [10, 30, 55, 70, 100]
    sens = build_idle_window_sensitivity(500)
    assert [s["idle_window_minutes"] for s in sens] == [2, 5, 10]
    assert sens[0]["billable_vm_hours"] < sens[1]["billable_vm_hours"] < sens[2]["billable_vm_hours"]
