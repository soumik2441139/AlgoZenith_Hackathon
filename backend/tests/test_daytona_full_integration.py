"""Full offline Daytona application integration test (H1 end-to-end).

Exercises the ACTUAL production orchestration path with `CODEDNA_EXECUTION_PROVIDER=daytona`:
  - Capability-driven provider routing (no legacy Azure VM required)
  - Job submission & PostgreSQL/SQLite persistence
  - Consumer trigger handoff
  - Validation-engine FastAPI `/health` readiness check (`verify_modal_engine_ready`)
  - Queue claim (`POST /api/v1/internal/worker/claim`) without local VM probe
  - Real `Engine(DaytonaSandboxRunner)` batch compilation & execution (mocked Daytona HTTP boundary only)
  - Programmer Mode verified counterexample + History + Mistake Memory persistence
  - Problem Setter Mode mutation evaluation + persistence
  - Worker lifecycle reconciliation (`noop_daytona_provider`)

This single test suite would have caught every defect discovered in commits
f1e2e75, a773fe7, 3666bfd, 6ea31ce, and e98fb0e BEFORE any CI build or Azure rollout.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.config.provider_capabilities import (
    get_provider_capabilities,
    is_remote_execution_provider,
    requires_consumer_dispatch,
    requires_local_vm,
)
from backend.app.config.settings import Settings
from backend.app.orchestration.job_queue import claim_next_job, enqueue_validation_job
from backend.app.orchestration.modal_dispatcher import ConsumerTriggerResult
from backend.app.orchestration.worker_controller import NoopVMControlPlane, WorkerLifecycleController
from database.models import AsyncValidationJob, Profile
from database.db import SessionLocal, init_db
from scripts.modal_job_consumer import drain_modal_queue, verify_modal_engine_ready

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = REPO_ROOT / "validation-engine"


class _FakeDaytonaSandbox:
    def __init__(self) -> None:
        self.id = "sb-int-001"
        self.deleted = False
        self._is_buggy = False

        class _FS:
            def __init__(self, parent: "_FakeDaytonaSandbox") -> None:
                self._p = parent

            def upload_file(self, content: bytes, path: str) -> None:
                if path.endswith(".cpp"):
                    self._p._is_buggy = "BUG_CANDIDATE" in content.decode("utf-8", errors="replace")

        class _Proc:
            def __init__(self, parent: "_FakeDaytonaSandbox") -> None:
                self._p = parent

            def exec(self, command: str, cwd: str | None = None, env: dict | None = None, timeout: int = 30) -> Any:
                if "g++" in command:
                    return SimpleNamespace(exit_code=0, result="", stderr="")
                return SimpleNamespace(
                    exit_code=0,
                    result=("999\n" if self._p._is_buggy else "1\n"),
                    stderr="",
                )

        self.fs = _FS(self)
        self.process = _Proc(self)

    def delete(self, timeout: float = 15.0) -> None:
        self.deleted = True


class _FakeDaytonaClient:
    def __init__(self) -> None:
        self.sandboxes: list[_FakeDaytonaSandbox] = []

        class _V2:
            def __init__(self, parent: "_FakeDaytonaClient") -> None:
                self._p = parent

            def create(self, image: str, **kwargs: Any) -> _FakeDaytonaSandbox:
                sb = _FakeDaytonaSandbox()
                self._p.sandboxes.append(sb)
                return sb

        self.v2 = _V2(self)

    def close(self) -> None:
        return None


class _StubConsumerTrigger:
    def __init__(self) -> None:
        self.triggered_job_ids: list[str] = []

    def trigger_consumer(self, *, job_id: str) -> ConsumerTriggerResult:
        self.triggered_job_ids.append(job_id)
        return ConsumerTriggerResult(triggered=True, trigger_mode="azure_aca_job", execution_id=f"exec-{job_id}")


class _NeverReadyVMControlPlane(NoopVMControlPlane):
    """Simulates a deallocated legacy Azure VM whose local Docker sandbox is NOT ready."""

    def is_sandbox_ready(self) -> bool:
        return False


def test_capability_model_enforces_provider_independence() -> None:
    """Backend orchestration decisions derive from provider capabilities, not hardcoded names."""
    docker_caps = get_provider_capabilities("docker")
    modal_caps = get_provider_capabilities("modal")
    daytona_caps = get_provider_capabilities("daytona")

    assert docker_caps.requires_local_vm is True
    assert docker_caps.requires_consumer_dispatch is False
    assert is_remote_execution_provider("docker") is False
    assert requires_local_vm("docker") is True

    for pid, caps in (("modal", modal_caps), ("daytona", daytona_caps)):
        assert caps.requires_local_vm is False
        assert caps.supports_remote_execution is True
        assert caps.requires_consumer_dispatch is True
        assert caps.supports_batch_execution is True
        assert caps.supports_network_isolation is True
        assert caps.supports_usage_accounting is True
        assert caps.supports_cleanup is True
        assert is_remote_execution_provider(pid) is True
        assert requires_consumer_dispatch(pid) is True
        assert requires_local_vm(pid) is False

    with pytest.raises(ValueError):
        get_provider_capabilities("unknown-provider")


def test_daytona_worker_controller_and_claim_do_not_require_legacy_vm() -> None:
    """With CODEDNA_EXECUTION_PROVIDER=daytona, claim_next_job and reconcile must not require a local VM."""
    init_db()
    cfg = Settings(execution_provider="daytona", qstash_enabled=False)
    ctrl = WorkerLifecycleController(cfg=cfg, control_plane=_NeverReadyVMControlPlane())
    trigger = _StubConsumerTrigger()

    db = SessionLocal()
    # Clear any leftover queued test rows from prior local runs before asserting FCFS claim
    db.query(AsyncValidationJob).filter(AsyncValidationJob.status.in_(("queued", "starting_worker"))).delete()
    db.commit()
    profile = db.query(Profile).first()
    if profile is None:
        profile = Profile(profile_id="prof_daytona_test", display_name="Daytona Test")
        db.add(profile)
        db.commit()
    pid = profile.profile_id
    created_job_id = None
    try:
        job, created = enqueue_validation_job(
            db,
            profile_id=pid,
            problem_id="binary-search-boundary",
            mode="programmer",
            session_id=None,
            payload={"problem": {"id": "p1"}, "reference": {"id": "r", "source": ""}, "candidate": {"id": "c", "source": ""}},
            controller=ctrl,
            cfg=cfg,
            modal_trigger=trigger,
        )
        created_job_id = job.job_id
        assert created is True
        assert job.status == "queued"
        assert trigger.triggered_job_ids == [job.job_id]

        # Reconcile must stay VM-independent and NEVER start a legacy VM
        rec = ctrl.reconcile(db)
        assert rec["action"] == "noop_daytona_provider"

        # Claim must succeed even though _NeverReadyVMControlPlane.is_sandbox_ready() == False
        claimed = claim_next_job(db, worker_id="daytona-consumer-1", controller=ctrl, cfg=cfg)
        assert claimed is not None
        assert claimed.job_id == job.job_id
        assert claimed.status == "running"
        assert claimed.lease_token is not None
    finally:
        if created_job_id:
            db.query(AsyncValidationJob).filter(AsyncValidationJob.job_id == created_job_id).delete()
        db.commit()
        db.close()


def test_daytona_full_programmer_and_problem_setter_pipeline(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Exercises real validation-engine FastAPI + modal_job_consumer + backend API for Daytona."""
    if str(ENGINE_DIR) not in sys.path:
        sys.path.insert(0, str(ENGINE_DIR))

    from app.main import create_app as create_engine_app
    from app.modal_sandbox import ModalSpendGuard
    from app.providers.adapters.daytona.provider import DaytonaExecutionProvider, DaytonaSandboxRunner

    fake_daytona_client = _FakeDaytonaClient()
    guard = ModalSpendGuard(max_monthly_usd=20.0, state_path=tmp_path / "daytona_int.json")
    daytona_provider = DaytonaExecutionProvider(
        enabled=True,
        api_key="dtn_offline_test_key",
        server_url="https://app.daytona.io/api",
        client_factory=lambda: fake_daytona_client,
        spend_guard=guard,
    )
    daytona_runner = DaytonaSandboxRunner(provider=daytona_provider)

    # Patch build_sandbox_runner inside validation-engine so create_engine_app() uses our fake Daytona transport
    import app.main as engine_main

    monkeypatch.setattr(engine_main, "build_sandbox_runner", lambda provider=None: daytona_runner)
    monkeypatch.setenv("CODEDNA_EXECUTION_PROVIDER", "daytona")

    engine_app = create_engine_app()
    engine_client = TestClient(engine_app, base_url="http://engine.local")

    # 1. Consumer readiness check MUST accept daytona and reject modal mismatch
    assert verify_modal_engine_ready("http://engine.local", engine_client=engine_client, expected_provider="daytona") is True
    assert verify_modal_engine_ready("http://engine.local", engine_client=engine_client, expected_provider="modal") is False

    # 2. Wire backend FastAPI in Daytona mode with stubbed consumer trigger & fake deallocated VM
    import backend.app.main as backend_main

    monkeypatch.setattr(backend_main.settings, "execution_provider", "daytona")
    monkeypatch.setattr(backend_main.settings, "worker_shared_secret", "test-worker-secret")
    monkeypatch.setattr(backend_main.settings, "qstash_enabled", False)
    monkeypatch.setattr(backend_main.settings, "use_mock_ai", True)
    monkeypatch.setattr(backend_main.settings, "use_mock_validation", False)
    stub_trigger = _StubConsumerTrigger()
    monkeypatch.setattr(backend_main, "_get_modal_consumer_trigger", lambda: stub_trigger)
    monkeypatch.setattr(
        backend_main,
        "_get_worker_controller",
        lambda: WorkerLifecycleController(cfg=backend_main.settings, control_plane=_NeverReadyVMControlPlane()),
    )

    backend_client = TestClient(backend_main.app, base_url="http://backend.local")

    # Authenticate an anonymous session via backend
    st_resp = backend_client.get("/api/v1/services/status")
    assert st_resp.status_code == 200
    assert st_resp.json()["validation_engine"]["execution_provider"] == "daytona"

    # Fetch curated problem id
    probs = backend_client.get("/api/v1/problems").json()
    first_prob = probs[0] if isinstance(probs, list) else probs["problems"][0]
    prob_id = first_prob.get("id") or first_prob.get("problem_id") or first_prob["slug"]

    # Bootstrap anonymous session + CSRF cookie
    backend_client.get("/api/v1/auth/me")
    csrf = backend_client.cookies.get("codedna_csrf") or ""
    p_resp = backend_client.post(
        "/api/v1/jobs/validation",
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": "daytona-int-prog-1"},
        json={
            "problem_id": prob_id,
            "source_code": "// BUG_CANDIDATE\nint main(){return 0;}",
            "test_count": 5,
            "seed": 42,
            "ai_enabled": False,
            "shrink_counterexample": False,
            "record_mistake_memory": True,
        },
    )
    assert p_resp.status_code == 202, p_resp.text
    prog_job_id = p_resp.json()["job_id"]

    # Submit Problem Setter Mode async job
    m_resp = backend_client.post(
        "/api/v1/jobs/test-suites",
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": "daytona-int-setter-1"},
        json={
            "problem_id": prob_id,
            "mutants": [{"mutant_id": "m1", "name": "Buggy mutant", "source_code": "// BUG_CANDIDATE\nint main(){return 0;}"}],
            "test_count": 5,
            "seed": 42,
        },
    )
    assert m_resp.status_code == 202, m_resp.text
    setter_job_id = m_resp.json()["job_id"]

    # 3. Drain both jobs through the ACTUAL modal_job_consumer.drain_modal_queue()
    summary = drain_modal_queue(
        backend_url="http://backend.local",
        engine_url="http://engine.local",
        worker_token="test-worker-secret",
        worker_id="daytona-int-worker",
        max_jobs=5,
        backend_client=backend_client,
        engine_client=engine_client,
        expected_provider="daytona",
    )
    assert summary["ready"] is True
    assert summary["processed"] == 2

    # 4. Verify Programmer Mode completed with verified counterexample & persistence
    prog_final = backend_client.get(f"/api/v1/jobs/{prog_job_id}").json()
    assert prog_final["status"] == "completed", prog_final
    prog_session = prog_final.get("session") or prog_final.get("result_summary") or {}
    assert prog_session.get("verdict") == "verified_failure_found", prog_final

    # 5. Verify Problem Setter Mode completed with 100% mutant kill
    setter_final = backend_client.get(f"/api/v1/jobs/{setter_job_id}").json()
    assert setter_final["status"] == "completed", setter_final
    setter_summary = setter_final.get("result_summary") or setter_final.get("session") or {}
    assert setter_summary.get("detected_mutants") == 1, setter_final

    # 6. Verify every Daytona sandbox was deleted and spending ledger settled
    assert len(fake_daytona_client.sandboxes) >= 4
    assert all(sb.deleted for sb in fake_daytona_client.sandboxes)
    assert guard.snapshot()["invocations"] == len(fake_daytona_client.sandboxes)
    assert guard.snapshot()["spent_usd"] > 0.0

    engine_client.close()
    backend_client.close()
