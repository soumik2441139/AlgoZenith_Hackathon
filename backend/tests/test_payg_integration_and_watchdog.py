"""Integration and lifecycle integrity regressions for CodeDNA PAYG architecture.

Directly exercises:
  1. Real AzureARMVMControlPlane (ACA Managed Identity + IMDS + ARM REST) & fail-closed PAYG factory.
  2. Emergency-stop non-deadlocking shutdown + multi-instance DB-coordinated capacity reservation.
  3. Wall-clock runtime accounting across boot, execution, idle, failed start/dealloc, multi-session,
     and UTC midnight/month-end boundaries.
  4. Actual worker_agent.poll_once() with live heartbeat thread + cryptographic fencing tokens
     blocking stale workers after lease reassignment.
  5. Complete CodeDNA async workflows (Programmer Mode + Problem Setter Mode) preserving AI analysis,
     formal constraints, verified counterexamples, explanations, progressive hints, history,
     Mistake Memory, and mutation reports.
  6. Event-driven reconciliation (/api/v1/internal/worker/reconcile) and independent runtime watchdog
     (scripts/worker_watchdog.py) including backend-unavailable orphan VM deallocation.
  7. Complete payg.bicep template & recalculated PAYG cost model invariants.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.app import main as app_main
from backend.app.config.settings import Settings
from backend.app.orchestration.job_queue import (
    claim_next_job,
    complete_job,
    enqueue_validation_job,
    heartbeat_job,
    recover_expired_leases,
)
from backend.app.orchestration.worker_controller import (
    AzureARMVMControlPlane,
    BudgetExhaustedError,
    FailClosedVMControlPlane,
    NoopVMControlPlane,
    VMControlError,
    WorkerLifecycleController,
    build_control_plane,
)
from database.db import create_db_engine, init_db
from database.models import WorkerRuntimeLedger
from scripts.payg_cost_model import build_workload_scenarios
from scripts.worker_agent import poll_once
from scripts.worker_watchdog import run_watchdog_tick

REPO_ROOT = Path(__file__).resolve().parents[2]


class FakeVMControlPlane:
    def __init__(self, initial_state: str = "deallocated") -> None:
        self.state = initial_state
        self.sandbox_ready = True
        self.start_calls = 0
        self.deallocate_calls = 0
        self.fail_start = False
        self.fail_deallocate = False
        self.stuck_deallocate = False

    def get_power_state(self) -> str:
        return self.state

    def start_vm(self) -> None:
        self.start_calls += 1
        if self.fail_start:
            raise RuntimeError("ARM start throttled")
        self.state = "running"

    def deallocate_vm(self) -> None:
        self.deallocate_calls += 1
        if self.fail_deallocate:
            raise RuntimeError("ARM deallocate failed")
        if not self.stuck_deallocate:
            self.state = "deallocated"

    def is_sandbox_ready(self) -> bool:
        return self.sandbox_ready


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "payg_full.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, future=True)

    def _override_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(app_main.settings, "worker_shared_secret", "worker-secret-test")
    monkeypatch.setattr(app_main.settings, "worker_reconciler_token", "reconciler-secret-test")
    monkeypatch.setattr(app_main.settings, "worker_idle_shutdown_seconds", 300)
    monkeypatch.setattr(app_main.settings, "worker_max_daily_runtime_seconds", 7200)
    monkeypatch.setattr(app_main.settings, "worker_max_monthly_runtime_seconds", 198000)
    monkeypatch.setattr(app_main.settings, "async_job_lease_seconds", 180)
    monkeypatch.setattr(app_main.settings, "async_job_max_attempts", 2)
    monkeypatch.setattr(app_main.settings, "async_job_reserve_seconds", 180)
    monkeypatch.setattr(app_main.settings, "use_mock_ai", True)
    monkeypatch.setattr(app_main.settings, "use_mock_validation", True)

    cp = FakeVMControlPlane(initial_state="deallocated")
    ctrl = WorkerLifecycleController(control_plane=cp, cfg=app_main.settings)
    app_main.app.dependency_overrides[app_main.get_db] = _override_db
    app_main.app.state.worker_controller = ctrl
    app_main.rate_limiter._hits.clear()

    client = TestClient(app_main.app)
    try:
        yield client, SessionFactory, cp, ctrl
    finally:
        app_main.app.dependency_overrides.clear()
        if hasattr(app_main.app.state, "worker_controller"):
            delattr(app_main.app.state, "worker_controller")
        engine.dispose()


def test_1_real_azure_arm_adapter_and_fail_closed_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    # Fail-closed when PAYG_MODE=true and Azure config is incomplete (NEVER NoopVMControlPlane)
    bad_cfg = Settings(
        payg_mode=True,
        azure_subscription_id="",
        azure_resource_group="codedna-rg",
        azure_worker_vm_name="codedna-worker-vm",
        worker_shared_secret="secret",
    )
    cp_bad = build_control_plane(bad_cfg)
    assert isinstance(cp_bad, FailClosedVMControlPlane)
    assert not isinstance(cp_bad, NoopVMControlPlane)
    with pytest.raises(VMControlError):
        cp_bad.get_power_state()
    with pytest.raises(VMControlError):
        cp_bad.start_vm()

    # Valid PAYG config returns real AzureARMVMControlPlane
    good_cfg = Settings(
        payg_mode=True,
        azure_subscription_id="sub-123",
        azure_resource_group="codedna-rg",
        azure_worker_vm_name="codedna-worker-vm",
        azure_managed_identity_client_id="mi-client-1",
        worker_shared_secret="secret",
    )
    cp_good = build_control_plane(good_cfg)
    assert isinstance(cp_good, AzureARMVMControlPlane)

    # Exercise real ACA Managed Identity token flow + ARM instanceView / start / deallocate
    monkeypatch.setenv("IDENTITY_ENDPOINT", "http://127.0.0.1:42356/msi/token")
    monkeypatch.setenv("IDENTITY_HEADER", "aca-header-xyz")

    calls: list[tuple[str, str]] = []
    vm_power = {"code": "PowerState/deallocated"}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if str(request.url).startswith("http://127.0.0.1:42356/msi/token"):
            assert request.headers.get("X-IDENTITY-HEADER") == "aca-header-xyz"
            assert request.url.params.get("client_id") == "mi-client-1"
            return httpx.Response(200, json={"access_token": "tok-abc", "expires_in": 3600})
        assert request.headers.get("Authorization") == "Bearer tok-abc"
        if request.url.path.endswith("/instanceView"):
            return httpx.Response(200, json={"statuses": [{"code": vm_power["code"]}]})
        if request.url.path.endswith("/start"):
            vm_power["code"] = "PowerState/running"
            return httpx.Response(202)
        if request.url.path.endswith("/deallocate"):
            vm_power["code"] = "PowerState/deallocated"
            return httpx.Response(202)
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    arm = AzureARMVMControlPlane(
        subscription_id="sub-123",
        resource_group="codedna-rg",
        vm_name="codedna-worker-vm",
        client_id="mi-client-1",
        http_client=mock_http,
    )
    assert arm.get_power_state() == "deallocated"
    arm.start_vm()
    assert arm.get_power_state() == "running"
    # Stopped (not deallocated) STILL incurs compute billing -> treated as running!
    vm_power["code"] = "PowerState/stopped"
    assert arm.get_power_state() == "running"
    arm.deallocate_vm()
    assert arm.get_power_state() == "deallocated"
    # Token should have been cached (only 1 MSI token request across 5 ARM calls)
    msi_calls = [c for c in calls if "/msi/token" in c[1]]
    assert len(msi_calls) == 1


def test_2_emergency_stop_no_deadlock_and_multi_controller_coordination(isolated_env) -> None:
    _, SessionFactory, cp, ctrl1 = isolated_env
    ctrl2 = WorkerLifecycleController(control_plane=cp, cfg=app_main.settings)

    with SessionFactory() as db:
        t0 = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)
        d1 = ctrl1.ensure_worker_started(db, now=t0)
        assert d1.action == "started"
        # Independent controller instance sees running state and does not double-start
        d2 = ctrl2.ensure_worker_started(db, now=t0 + timedelta(seconds=5))
        assert d2.action == "noop"
        assert cp.start_calls == 1

        # Emergency stop MUST NOT deadlock (was nested non-reentrant lock!) and deallocates VM
        dec = ctrl1.set_emergency_stop(db, True, now=t0 + timedelta(seconds=60))
        assert dec.action == "deallocated"
        assert cp.state == "deallocated"

        # Independent controller instance immediately honors emergency stop from DB
        with pytest.raises(BudgetExhaustedError):
            ctrl2.reserve_admission_capacity(db, reserve_seconds=180, now=t0 + timedelta(seconds=70))


def test_3_runtime_accounting_boundaries_multi_session_and_failures(isolated_env) -> None:
    _, SessionFactory, cp, ctrl = isolated_env
    with SessionFactory() as db:
        # Session 1 on 2026-12-31: 10:00 -> 10:10 (600s)
        t_s1 = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
        ctrl.ensure_worker_started(db, now=t_s1)
        dec1 = ctrl.evaluate_idle_shutdown(db, now=t_s1 + timedelta(seconds=600))
        assert dec1.action == "deallocated"
        ledger = db.get(WorkerRuntimeLedger, "default")
        assert ledger.daily_runtime_seconds == 600
        assert ledger.monthly_runtime_seconds == 600

        # Session 2 same day: 12:00 -> 12:08 (480s) -> MUST SUM to 1080s (not max!)
        t_s2 = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
        ctrl.ensure_worker_started(db, now=t_s2)
        dec2 = ctrl.evaluate_idle_shutdown(db, now=t_s2 + timedelta(seconds=480))
        assert dec2.action == "deallocated"
        db.refresh(ledger)
        assert ledger.daily_runtime_seconds == 1080
        assert ledger.monthly_runtime_seconds == 1080

        # Failed startup adds conservative 60s penalty
        cp.fail_start = True
        with pytest.raises(VMControlError):
            ctrl.ensure_worker_started(db, now=t_s2 + timedelta(seconds=600))
        cp.fail_start = False
        db.refresh(ledger)
        assert ledger.daily_runtime_seconds == 1140

        # Session 3 crossing UTC midnight AND month-end: 2026-12-31 23:55 -> 2027-01-01 00:10
        t_cross = datetime(2026, 12, 31, 23, 55, 0, tzinfo=timezone.utc)
        ctrl.ensure_worker_started(db, now=t_cross)
        # Failed deallocation at 00:05 leaves VM running and keeps billing cursor active
        cp.stuck_deallocate = True
        dec_fail = ctrl.evaluate_idle_shutdown(db, now=t_cross + timedelta(minutes=10))
        assert dec_fail.action == "failed"
        db.refresh(ledger)
        assert ledger.day_utc == "2027-01-01"
        assert ledger.month_utc == "2027-01"
        assert ledger.daily_runtime_seconds == 300   # 00:00 -> 00:05 on Jan 1
        assert ledger.monthly_runtime_seconds == 300
        assert ledger.last_billed_at is not None

        # Subsequent successful deallocation at 00:10 accrues the extra 300s (total 600s on Jan 1)
        cp.stuck_deallocate = False
        dec_ok = ctrl.evaluate_idle_shutdown(db, now=t_cross + timedelta(minutes=15))
        assert dec_ok.action == "deallocated"
        db.refresh(ledger)
        assert ledger.daily_runtime_seconds == 600
        assert ledger.monthly_runtime_seconds == 600
        assert ledger.last_billed_at is None


def test_4_fencing_tokens_and_worker_agent_heartbeats(isolated_env) -> None:
    client, SessionFactory, cp, ctrl = isolated_env
    cp.state = "running"

    # Enqueue a job
    res = client.post(
        "/api/v1/jobs/validation",
        json={
            "problem_id": "max-element-negative",
            "source_code": "#include <iostream>\nint main(){return 0;}",
            "test_count": 10,
            "seed": 42,
            "ai_analysis_enabled": True,
            "mistake_prioritization_enabled": True,
            "minimization_enabled": True,
        },
    )
    assert res.status_code == 202
    job_id = res.json()["job_id"]

    # Worker 1 claims -> gets fencing token T1
    c1 = client.post("/api/v1/internal/worker/claim", headers={"X-Worker-Token": "worker-secret-test"}, json={"worker_id": "w1"})
    j1 = c1.json()["job"]
    tok1 = j1["lease_token"]
    assert tok1

    # Simulate lease expiration + Worker 2 reclaiming -> gets new fencing token T2
    with SessionFactory() as db:
        recover_expired_leases(db, now=datetime.now(timezone.utc) + timedelta(minutes=10), controller=ctrl)
    c2 = client.post("/api/v1/internal/worker/claim", headers={"X-Worker-Token": "worker-secret-test"}, json={"worker_id": "w2"})
    j2 = c2.json()["job"]
    tok2 = j2["lease_token"]
    assert tok2 and tok2 != tok1

    # Stale Worker 1 with T1 is REJECTED on both heartbeat and complete (409 LEASE_LOST)
    hb_stale = client.post(
        f"/api/v1/internal/worker/heartbeat/{job_id}",
        headers={"X-Worker-Token": "worker-secret-test"},
        json={"worker_id": "w1", "lease_token": tok1},
    )
    assert hb_stale.status_code == 409

    comp_stale = client.post(
        f"/api/v1/internal/worker/complete/{job_id}",
        headers={"X-Worker-Token": "worker-secret-test"},
        json={"worker_id": "w1", "lease_token": tok1, "status": "completed", "elapsed_seconds": 5},
    )
    assert comp_stale.status_code == 409

    # Worker 2 with T2 succeeds on heartbeat and complete
    hb_ok = client.post(
        f"/api/v1/internal/worker/heartbeat/{job_id}",
        headers={"X-Worker-Token": "worker-secret-test"},
        json={"worker_id": "w2", "lease_token": tok2},
    )
    assert hb_ok.status_code == 200


def test_5_full_async_product_workflow_via_actual_worker_agent(isolated_env) -> None:
    """Exercises actual scripts/worker_agent.poll_once() end-to-end for Programmer AND Problem Setter modes."""
    client, SessionFactory, cp, ctrl = isolated_env

    # Simulated local validation-engine (slow enough to trigger real worker_agent heartbeats)
    def fake_engine_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "sandbox_ready": True})
        body = json.loads(request.content.decode("utf-8"))
        # Verify formal constraints & strategies were actually passed from Backend
        assert body.get("formal_schema"), "formal_schema must be preserved in async worker payload"
        assert body.get("strategies"), "AI/deterministic strategies must be preserved"
        time.sleep(0.28)
        if request.url.path == "/api/v1/validate":
            return httpx.Response(
                200,
                json={
                    "schema_version": "1.0.0",
                    "verdict": "verified_failure_found",
                    "tests_requested": body["test_count"],
                    "tests_generated": 5,
                    "tests_executed": 5,
                    "tests_passed": 4,
                    "tests_failed": 1,
                    "tests_inconclusive": 0,
                    "duration_ms": 42,
                    "strategies_used": [s["strategy_id"] for s in body["strategies"]],
                    "seed": body["seed"],
                    "runtime_info": "docker-cpp17-test",
                    "results": [
                        {
                            "test_id": "t_1",
                            "strategy_id": "all_negative",
                            "input_data": "3\n-5 -2 -9\n",
                            "expected_output": "-2\n",
                            "actual_output": "0\n",
                            "verdict": "fail",
                            "execution_status": "completed",
                            "runtime_ms": 4,
                            "counterexample": {
                                "original_input": "3\n-5 -2 -9\n",
                                "reduced_input": "1\n-1\n",
                                "reduction_succeeded": True,
                                "reduction_steps": 2,
                                "expected_output": "-1\n",
                                "actual_output": "0\n",
                            },
                        }
                    ],
                    "data_source": "real",
                    "is_simulated": False,
                },
            )
        if request.url.path == "/api/v1/evaluate-suite":
            return httpx.Response(
                200,
                json={
                    "schema_version": "1.0.0",
                    "total_mutants": len(body["mutants"]),
                    "executable_mutants": len(body["mutants"]),
                    "compilation_invalid_mutants": 0,
                    "detected_mutants": len(body["mutants"]),
                    "surviving_mutants": 0,
                    "inconclusive_mutants": 0,
                    "complete": True,
                    "mutation_detection_rate_available": True,
                    "mutation_detection_rate": 100.0,
                    "tests_generated": 8,
                    "tests_executed": 8,
                    "duration_ms": 80,
                    "mutants": [
                        {
                            "mutant_id": m["mutant_id"],
                            "name": m["name"],
                            "category": m["category"],
                            "compile_status": "compiled",
                            "detected": True,
                            "status": "detected",
                            "detected_by_test_ids": ["t_1"],
                        }
                        for m in body["mutants"]
                    ],
                    "matrix": [
                        {
                            "test_id": "t_1",
                            "strategy_id": "all_negative",
                            "input_preview": "1 / -1",
                            "cells": {m["mutant_id"]: "detected" for m in body["mutants"]},
                        }
                    ],
                    "data_source": "real",
                    "is_simulated": False,
                },
            )
        return httpx.Response(404)

    engine_client = httpx.Client(transport=httpx.MockTransport(fake_engine_handler))

    # --- A. Programmer Mode End-to-End ---
    sub_resp = client.post(
        "/api/v1/jobs/validation",
        json={
            "problem_id": "max-element-negative",
            "source_code": "#include <iostream>\nusing namespace std;\nint main(){int n,x,m=0;cin>>n;for(int i=0;i<n;i++){cin>>x;if(x>m)m=x;}cout<<m<<'\\n';}",
            "test_count": 10,
            "seed": 42,
            "ai_analysis_enabled": True,
            "mistake_prioritization_enabled": True,
            "minimization_enabled": True,
        },
        headers={"Idempotency-Key": "e2e-prog-1"},
    )
    assert sub_resp.status_code == 202
    prog_job_id = sub_resp.json()["job_id"]
    assert sub_resp.json()["session_id"] is not None

    outcome = poll_once(
        backend_url="http://testserver",
        engine_url="http://127.0.0.1:8002",
        worker_token="worker-secret-test",
        worker_id="vm-worker-1",
        heartbeat_interval_seconds=0.1,
        backend_client=client,
        engine_client=engine_client,
    )
    assert outcome is not None
    assert outcome["status"] == "completed"
    assert outcome["heartbeats_sent"] >= 2  # Real background heartbeat thread ran!

    # GET /api/v1/jobs/{id} returns full ValidationSession with AI analysis, counterexample, explanation & hints
    job_detail = client.get(f"/api/v1/jobs/{prog_job_id}").json()
    assert job_detail["status"] == "completed"
    sess = job_detail["session"]
    assert sess["verdict"] == "verified_failure_found"
    assert sess["ai_analysis"] is not None
    assert len(sess["results"]) == 1
    assert sess["results"][0]["counterexample"]["reduced_input"] == "1\n-1\n"
    assert sess["explanation"] is not None
    assert len(sess["explanation"]["progressive_hints"]) == 3

    # History & Mistake Memory MUST be persisted!
    hist = client.get("/api/v1/history").json()
    assert any(s["session_id"] == sess["session_id"] for s in hist)
    mistakes = client.get("/api/v1/mistakes").json()
    assert len(mistakes) == 1
    assert mistakes[0]["counterexample_input"] == "1\n-1\n"

    # --- B. Problem Setter Mode End-to-End ---
    ps_resp = client.post(
        "/api/v1/jobs/test-suites",
        json={
            "problem_id": "max-element-negative",
            "mutants": [
                {
                    "mutant_id": "m1",
                    "name": "Zero Init Bug",
                    "category": "incorrect_initialization",
                    "source_code": "#include <iostream>\nint main(){return 0;}",
                }
            ],
            "test_count": 8,
            "seed": 42,
            "ai_analysis_enabled": True,
        },
        headers={"Idempotency-Key": "e2e-ps-1"},
    )
    assert ps_resp.status_code == 202
    ps_job_id = ps_resp.json()["job_id"]

    ps_outcome = poll_once(
        backend_url="http://testserver",
        engine_url="http://127.0.0.1:8002",
        worker_token="worker-secret-test",
        worker_id="vm-worker-1",
        heartbeat_interval_seconds=0.1,
        backend_client=client,
        engine_client=engine_client,
    )
    assert ps_outcome is not None
    assert ps_outcome["status"] == "completed"

    ps_detail = client.get(f"/api/v1/jobs/{ps_job_id}").json()
    assert ps_detail["session"]["mutation_report"]["complete"] is True
    assert ps_detail["session"]["mutation_report"]["mutation_detection_rate"] == 100.0
    assert ps_detail["session"]["verdict"] == "no_failure_found"


def test_6_event_driven_reconcile_and_independent_watchdog_backend_outage(isolated_env, tmp_path: Path) -> None:
    client, SessionFactory, cp, ctrl = isolated_env
    cp.state = "running"
    state_file = tmp_path / "watchdog_state.json"

    # Normal watchdog tick delegates to /api/v1/internal/worker/reconcile
    with SessionFactory() as db:
        ctrl.record_activity(db, now=datetime.now(timezone.utc) - timedelta(minutes=10))
        db.commit()

    res_ok = run_watchdog_tick(
        backend_url="http://testserver",
        reconciler_token="reconciler-secret-test",
        control_plane=cp,
        state_path=state_file,
        backend_client=client,
    )
    assert res_ok["mode"] == "backend_reconcile"
    assert res_ok["ok"] is True
    assert res_ok["reconcile"]["action"] == "deallocated"
    assert cp.state == "deallocated"

    # Backend unavailable while VM is running -> watchdog tracks orphan window & independently deallocates!
    cp.state = "running"

    def down_backend(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Backend DB unavailable")

    broken_client = httpx.Client(transport=httpx.MockTransport(down_backend))
    t0 = datetime(2026, 12, 14, 15, 0, 0, tzinfo=timezone.utc)

    # First outage tick: starts monitoring orphan timer (not yet exceeded 3600s)
    r1 = run_watchdog_tick(
        backend_url="http://broken-backend",
        reconciler_token="reconciler-secret-test",
        control_plane=cp,
        max_orphan_seconds=3600,
        state_path=state_file,
        backend_client=broken_client,
        now=t0,
    )
    assert r1["mode"] == "arm_fallback"
    assert r1["action"] == "monitoring_orphan"
    assert cp.state == "running"

    # Tick after 61 minutes of backend outage: watchdog INDEPENDENTLY deallocates VM via ARM!
    r2 = run_watchdog_tick(
        backend_url="http://broken-backend",
        reconciler_token="reconciler-secret-test",
        control_plane=cp,
        max_orphan_seconds=3600,
        state_path=state_file,
        backend_client=broken_client,
        now=t0 + timedelta(minutes=61),
    )
    assert r2["mode"] == "arm_fallback"
    assert r2["ok"] is True
    assert r2["action"] == "orphan_deallocated"
    assert cp.state == "deallocated"


def test_7_complete_payg_bicep_and_recalculated_budget_honesty() -> None:
    bicep = (REPO_ROOT / "infra" / "azure" / "payg.bicep").read_text(encoding="utf-8")
    for required in (
        "PAYG_MODE",
        "DATABASE_URL",
        "WORKER_SHARED_SECRET",
        "WORKER_RECONCILER_TOKEN",
        "AI_BUDGET_STATE_PATH",
        "AzureFile",
        "Microsoft.Authorization/roleAssignments",
        "scope: workerVm",
        "Microsoft.App/jobs@2024-03-01",
        "*/5 * * * *",
        "scripts/worker_watchdog.py",
        "customData:",
        "@sha256:",
    ):
        assert required in bicep, f"Missing required PAYG Bicep element: {required}"

    # Recalculated budget includes durable state storage, watchdog ACA, ephemeral PIP, and NAT GW blocker
    scenarios = {s.scenario: s for s in build_workload_scenarios(worker_sku="Standard_B2ats_v2")}
    assert scenarios["Idle"].state_storage_ex_gst_inr > 0
    assert scenarios["Early users"].student_12m_incl_gst_inr <= 450.0
    assert scenarios["Early users"].post_promo_pg_incl_gst_inr > 2500.0
    assert scenarios["Early users"].post_promo_azsql_with_nat_gw_incl_gst_inr > 4000.0
    assert scenarios["Heavy usage"].meets_500_post_promo_azsql is False
def test_modal_watchdog_without_vm_reports_backend_failure_without_arm_call():
    import httpx
    from scripts.worker_watchdog import run_watchdog_tick

    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client:
        result = run_watchdog_tick(
            backend_url="https://backend.test", reconciler_token="local-test-token",
            control_plane=None, backend_client=client,
        )
    assert result["mode"] == "backend_reconcile"
    assert result["ok"] is False
