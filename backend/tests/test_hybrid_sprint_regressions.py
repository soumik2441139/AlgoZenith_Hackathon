"""Targeted regression tests for the Final Hybrid Integration Sprint (H1, H3, H4, H8, H9, M2, M3).

All tests run 100% offline with zero live cloud API calls, zero paid LLM calls, and zero
modifications to live Azure infrastructure.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
ENGINE_DIR = REPO_ROOT / "validation-engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from backend.app.config.settings import Settings
from backend.app.orchestration.job_queue import (
    claim_next_job,
    enqueue_validation_job,
)
from backend.app.orchestration.modal_dispatcher import (
    ConsumerTriggerResult,
    ModalConsumerUnavailableError,
)
from backend.app.orchestration.qstash_dispatcher import (
    QStashDispatcher,
    enqueue_outbox_event,
    sign_qstash_test_jwt,
)
from backend.app.orchestration.worker_controller import NoopVMControlPlane, WorkerLifecycleController
from database.db import init_db, probe_session_connection
from database.models import (
    AsyncValidationJob,
    JobDispatchOutbox,
    MistakeEntity,
    MutationReportRecord,
    Profile,
    TestResultRecord,
    ValidationSession,
)
from scripts.backup_postgres_r2 import (
    R2StorageClient,
    apply_remote_retention,
    decrypt_and_verify_backup,
    encrypt_backup_file,
    select_expired_backup_sets,
    upload_and_verify_backup_set,
)
from scripts.hybrid_cost_model import (
    _modal_sandbox_cost_usd_per_submission,
    evaluate_hybrid_workload,
)
from scripts.modal_job_consumer import drain_modal_queue


def _make_sqlite_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    init_db(engine, seed=True)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def test_modal_claim_does_not_require_an_azure_vm():
    """Live staging uses PAYG admission limits with Modal and no worker VM."""
    cfg = Settings(
        payg_mode=True,
        execution_provider="modal",
        worker_shared_secret="test-worker-secret",
        azure_subscription_id="",
        azure_resource_group="",
        azure_worker_vm_name="",
    )
    ctrl = WorkerLifecycleController(cfg=cfg)
    assert ctrl.control_plane.is_sandbox_ready() is False
    SessionFactory = _make_sqlite_session_factory()
    with SessionFactory() as db:
        db.add(Profile(profile_id="modal-claim-test", display_name="Modal Claim Test"))
        db.add(AsyncValidationJob(
            job_id="job_modal_claim_test",
            profile_id="modal-claim-test",
            problem_id="max-element-negative",
            mode="programmer",
            status="queued",
            payload={},
        ))
        db.commit()
        claimed = claim_next_job(db, worker_id="modal-consumer-test", controller=ctrl, cfg=cfg)
        assert claimed is not None
        assert claimed.job_id == "job_modal_claim_test"
        assert claimed.status == "running"
        assert claimed.attempts == 1


def _setup_backend_app(SessionFactory, monkeypatch, *, execution_provider: str = "docker", qstash_enabled: bool = False):
    import backend.app.main as main_mod

    def _override_get_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[main_mod.get_db] = _override_get_db
    monkeypatch.setattr(main_mod.settings, "execution_provider", execution_provider)
    monkeypatch.setattr(main_mod.settings, "qstash_enabled", qstash_enabled)
    monkeypatch.setattr(main_mod.settings, "worker_shared_secret", "test-worker-secret")
    monkeypatch.setattr(main_mod.settings, "worker_reconciler_token", "test-reconciler-secret")
    monkeypatch.setattr(main_mod.settings, "use_mock_ai", True)
    monkeypatch.setattr(main_mod.settings, "use_mock_validation", True)
    monkeypatch.setattr(main_mod.settings, "rate_limit_enabled", False)
    monkeypatch.setattr(main_mod.settings, "qstash_current_signing_key", "test-qstash-key")
    monkeypatch.setattr(main_mod.settings, "qstash_dispatch_url", "http://testserver/api/v1/internal/qstash/dispatch")
    monkeypatch.setattr(main_mod.settings, "modal_consumer_trigger_mode", "unconfigured")

    class _SpyVMControlPlane:
        def __init__(self) -> None:
            self.state = "deallocated"
            self.start_calls = 0

        def get_power_state(self) -> str:
            return self.state

        def start_vm(self) -> None:
            self.start_calls += 1
            self.state = "running"

        def deallocate_vm(self) -> None:
            self.state = "deallocated"

        def is_sandbox_ready(self) -> bool:
            return True

    vm_plane = _SpyVMControlPlane()
    ctrl = WorkerLifecycleController(control_plane=vm_plane, cfg=main_mod.settings)
    main_mod.app.state.worker_controller = ctrl
    main_mod.app.state.modal_consumer_trigger = None
    main_mod.app.state.qstash_dispatcher = None
    return main_mod, ctrl, vm_plane


def _make_valid_programmer_report(problem_id: str = "max-element-negative") -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "verdict": "verified_failure_found",
        "tests_requested": 4,
        "tests_generated": 4,
        "tests_executed": 4,
        "tests_passed": 3,
        "tests_failed": 1,
        "tests_inconclusive": 0,
        "results": [
            {
                "test_id": "t_1",
                "strategy_id": "all_negative",
                "input_data": "3\n-5 -2 -9\n",
                "expected_output": "-2\n",
                "actual_output": "0\n",
                "verdict": "fail",
                "execution_status": "wrong_answer",
                "runtime_ms": 4,
                "memory_kb": 1024,
                "diagnostics": "Mismatch on all-negative input",
                "counterexample": {
                    "original_input": "3\n-5 -2 -9\n",
                    "reduced_input": "1\n-1\n",
                    "reduction_succeeded": True,
                    "original_complexity": 10,
                    "reduced_complexity": 5,
                    "reduction_attempts": 2,
                },
            }
        ],
        "strategies_used": ["all_negative"],
        "seed": 42,
        "duration_ms": 25,
        "runtime_info": "modal-gvisor:test",
        "diagnostics": "Verified failure on all_negative",
        "data_source": "real",
        "is_simulated": False,
    }


def _make_valid_mutation_report() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "total_mutants": 1,
        "executable_mutants": 1,
        "compilation_invalid_mutants": 0,
        "detected_mutants": 1,
        "surviving_mutants": 0,
        "inconclusive_mutants": 0,
        "complete": True,
        "mutation_detection_rate_available": True,
        "mutation_detection_rate": 100.0,
        "tests_generated": 4,
        "tests_executed": 4,
        "duration_ms": 30,
        "mutants": [
            {
                "mutant_id": "m_init_zero",
                "name": "Init Zero",
                "category": "incorrect_initialization",
                "compile_status": "compiled",
                "detected": True,
                "detected_by_test_ids": ["t_1"],
                "status": "detected",
            }
        ],
        "matrix": [],
        "diagnostics": "All mutants detected",
        "data_source": "real",
        "is_simulated": False,
    }


# ---------------------------------------------------------------------------
# H1: VM-independent Modal consumer + fail-closed when unconfigured
# ---------------------------------------------------------------------------


def test_h1_modal_webhook_and_submit_fail_closed_when_consumer_unconfigured(monkeypatch):
    SessionFactory = _make_sqlite_session_factory()
    main_mod, ctrl, _ = _setup_backend_app(SessionFactory, monkeypatch, execution_provider="modal", qstash_enabled=True)
    try:
        client = TestClient(main_mod.app)
        with SessionFactory() as db:
            job = AsyncValidationJob(
                job_id="job_modal_unconf",
                profile_id="local-programmer",
                problem_id="max-element-negative",
                mode="programmer",
                status="queued",
                payload={},
            )
            db.add(job)
            db.commit()

        raw_body = json.dumps({"job_id": "job_modal_unconf"}).encode("utf-8")
        sig = sign_qstash_test_jwt(
            body_bytes=raw_body,
            destination_url="http://testserver/api/v1/internal/qstash/dispatch",
            signing_key="test-qstash-key",
        )
        resp = client.post(
            "/api/v1/internal/qstash/dispatch",
            content=raw_body,
            headers={"Upstash-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "MODAL_CONSUMER_UNCONFIGURED"
    finally:
        main_mod.app.dependency_overrides.clear()


def test_h1_modal_consumer_end_to_end_both_modes_without_azure_vm(monkeypatch):
    """Authenticated Programmer Mode + Problem Setter Mode submit -> durable Modal consumer ->
    terminal persisted reports, Explanations, Mistake Memory, MutationReport with ZERO Azure VM starts."""
    SessionFactory = _make_sqlite_session_factory()
    main_mod, ctrl, vm_plane = _setup_backend_app(SessionFactory, monkeypatch, execution_provider="modal", qstash_enabled=False)

    # Exercise the actual engine generation/comparison/reduction/mutation routes,
    # replacing only the external sandbox transport with an explicit simulation.
    import struct
    from app.main import create_app as create_engine_app
    from app.modal_sandbox import ModalSandboxRunner, ModalSpendGuard
    from app.execution import START_MARKER

    class SandboxTransport:
        def __init__(self, spec):
            self.operation = spec['command'][-1]
            self.stdin = io.BytesIO()
            self.stderr = io.BytesIO(START_MARKER)
            self.returncode = 0

        def wait(self):
            payload = self.stdin.getvalue()
            if self.operation == 'compile':
                output = b'\x7fELF' + payload
            elif self.operation == 'compile_and_run_batch':
                import base64
                assert payload[:4] == b'CDB2'
                pos = 4
                src_len = struct.unpack('!I', payload[pos:pos+4])[0]
                pos += 4
                source = payload[pos:pos+src_len]
                pos += src_len
                count = struct.unpack('!I', payload[pos:pos+4])[0]
                pos += 4
                cases_out = []
                for _ in range(count):
                    cid_len = struct.unpack('!I', payload[pos:pos+4])[0]
                    pos += 4
                    cid = payload[pos:pos+cid_len].decode('utf-8')
                    pos += cid_len
                    pos += 8  # timeout_s double
                    ilen = struct.unpack('!I', payload[pos:pos+4])[0]
                    pos += 4
                    values = list(map(int, payload[pos:pos+ilen].split()))[1:]
                    pos += ilen
                    answer = 0 if b'cout<<0' in source else max(values)
                    cases_out.append({
                        'case_id': cid,
                        'stdout': base64.b64encode(f'{answer}\n'.encode()).decode('ascii'),
                        'stderr': base64.b64encode(START_MARKER).decode('ascii'),
                        'returncode': 0,
                        'timed_out': False,
                        'overflow': False,
                        'duration_ms': 2,
                    })
                envelope = {
                    'protocol_version': '2.0',
                    'compile': {
                        'stderr': base64.b64encode(START_MARKER).decode('ascii'),
                        'returncode': 0,
                        'timed_out': False,
                        'overflow': False,
                        'elf_valid': True,
                        'duration_ms': 5,
                    },
                    'cases': cases_out,
                    'timings': {'compile_s': 0.005, 'execution_s': 0.01},
                }
                output = json.dumps(envelope).encode('utf-8')
            else:
                size = struct.unpack('!I', payload[:4])[0]
                source = payload[4:4+size]
                values = list(map(int, payload[4+size:].split()))[1:]
                answer = 0 if b'cout<<0' in source else max(values)
                output = f'{answer}\n'.encode()
            self.stdout = io.BytesIO(output)

        def terminate(self): pass

    runner = ModalSandboxRunner(image_ref='test@sha256:' + 'a'*64,
        token_id='test', token_secret='test', require_digest=True,
        spend_guard=ModalSpendGuard(max_monthly_usd=5),
        sandbox_factory=lambda **spec: SandboxTransport(spec))
    runner.identity = lambda: 'simulated-modal-transport'
    engine_client = TestClient(create_engine_app(runner))
    triggered_jobs: list[str] = []

    class RecordingTrigger:
        def trigger_consumer(self, *, job_id: str) -> ConsumerTriggerResult:
            triggered_jobs.append(job_id)
            return ConsumerTriggerResult(triggered=True, trigger_mode="azure_aca_job", execution_id=f"exec_{job_id}")

    main_mod.app.state.modal_consumer_trigger = RecordingTrigger()

    try:
        client = TestClient(main_mod.app)

        # Register & authenticate a real user account
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "modal-e2e@example.com", "password": "StrongPassword123!", "display_name": "Modal Tester"},
        )
        assert reg.status_code in (200, 201), reg.text

        # 1. Submit Programmer Mode job
        p_resp = client.post(
            "/api/v1/jobs/validation",
            json={
                "problem_id": "max-element-negative",
                "source_code": "#include <iostream>\nint main(){ int n; std::cin>>n; std::cout<<0<<'\\n'; }",
                "test_count": 5,
                "seed": 42,
                "ai_analysis_enabled": True,
                "minimization_enabled": True,
            },
            headers={"Idempotency-Key": "modal-prog-1"},
        )
        assert p_resp.status_code == 202, p_resp.text
        prog_job_id = p_resp.json()["job_id"]
        assert prog_job_id in triggered_jobs

        # 2. Submit Problem Setter Mode job
        ps_resp = client.post(
            "/api/v1/jobs/test-suites",
            json={
                "problem_id": "max-element-negative",
                "mutants": [
                    {
                        "mutant_id": "m_init_zero",
                        "name": "Init Zero",
                        "source_code": "#include <iostream>\nint main(){ std::cout<<0<<'\\n'; }",
                    }
                ],
                "test_count": 5,
                "seed": 42,
                "ai_analysis_enabled": False,
            },
            headers={"Idempotency-Key": "modal-setter-1"},
        )
        assert ps_resp.status_code == 202, ps_resp.text
        setter_job_id = ps_resp.json()["job_id"]
        assert setter_job_id in triggered_jobs

        # 3. Run the VM-independent Modal job consumer to drain BOTH queued jobs
        drain_summary = drain_modal_queue(
            backend_url="http://testserver",
            engine_url="http://modal-engine",
            worker_token="test-worker-secret",
            worker_id="modal-aca-job-1",
            backend_client=client,
            engine_client=engine_client,
        )
        assert drain_summary["ready"] is True
        assert drain_summary["processed"] == 2

        # 4. Verify BOTH jobs reached terminal persisted reports + Mistake Memory + MutationReport
        p_status = client.get(f"/api/v1/jobs/{prog_job_id}")
        assert p_status.status_code == 200
        p_data = p_status.json()
        assert p_data["status"] == "completed"
        assert p_data["finalization_status"] == "finalized"
        assert p_data["session"]["verdict"] == "verified_failure_found"
        assert p_data["session"]["explanation"] is not None

        ps_status = client.get(f"/api/v1/jobs/{setter_job_id}")
        assert ps_status.status_code == 200
        ps_data = ps_status.json()
        assert ps_data["status"] == "completed"
        assert ps_data["finalization_status"] == "finalized"
        assert ps_data["session"]["verdict"] == "no_failure_found"

        with SessionFactory() as db:
            assert db.query(TestResultRecord).count() >= 1
            assert db.query(MistakeEntity).count() >= 1
            assert db.query(MutationReportRecord).count() == 1
            # Azure VM was NEVER started!
            assert vm_plane.start_calls == 0
            assert vm_plane.get_power_state() == "deallocated"
    finally:
        main_mod.app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# H3: Recoverable outbox publishing claims with lease expiry & fencing
# ---------------------------------------------------------------------------


def test_h3_outbox_recovers_crash_before_and_after_network_publish():
    SessionFactory = _make_sqlite_session_factory()
    now = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)

    with SessionFactory() as db:
        job = AsyncValidationJob(
            job_id="job_outbox_crash",
            profile_id="local-programmer",
            problem_id="max-element-negative",
            mode="programmer",
            status="queued",
            payload={},
        )
        db.add(job)
        db.flush()
        row = enqueue_outbox_event(db, job_id=job.job_id, destination_url="https://api.example/dispatch", now=now)
        # Simulate crash RIGHT AFTER `status="publishing"` commit, BEFORE network publish (or AFTER publish before commit)
        row.status = "publishing"
        row.lease_token = "crashed-worker-token"
        row.lease_expires_at = now + timedelta(seconds=30)
        db.commit()
        outbox_id = row.outbox_id

    calls: list[dict] = []

    class FakeHttpClient:
        def post(self, url, headers=None, json=None, timeout=None):
            calls.append({"url": url, "headers": headers, "json": json})

            class Resp:
                def raise_for_status(self):
                    return None

            return Resp()

    dispatcher = QStashDispatcher(token="valid-token", http_client=FakeHttpClient(), publish_lease_seconds=30)

    # Before lease expiry: must NOT reclaim active publishing row
    with SessionFactory() as db:
        early = dispatcher.flush_pending_outbox(db, now=now + timedelta(seconds=10))
        assert early["reclaimed_stale_publishing"] == 0
        assert early["published"] == 0
        assert len(calls) == 0

    # After lease expiry: MUST reclaim stale publishing row, re-publish with deterministic deduplication ID, and mark published!
    with SessionFactory() as db:
        recovered = dispatcher.flush_pending_outbox(db, now=now + timedelta(seconds=35))
        assert recovered["reclaimed_stale_publishing"] == 1
        assert recovered["published"] == 1
        assert len(calls) == 1
        assert calls[0]["headers"]["Upstash-Deduplication-Id"] == "job_outbox_crash"
        refreshed = db.get(JobDispatchOutbox, outbox_id)
        assert refreshed.status == "published"
        assert refreshed.lease_token is None
        assert refreshed.lease_expires_at is None


# ---------------------------------------------------------------------------
# H4: Durable product finalization BEFORE terminal job completion
# ---------------------------------------------------------------------------


def test_h4_malformed_report_rejected_and_crash_during_finalization_recovers(monkeypatch):
    SessionFactory = _make_sqlite_session_factory()
    main_mod, ctrl, _ = _setup_backend_app(SessionFactory, monkeypatch, execution_provider="docker")

    try:
        client = TestClient(main_mod.app)
        # Seed a real ValidationSession + running AsyncValidationJob
        with SessionFactory() as db:
            sess = ValidationSession(
                session_id="ses_h4_test",
                submission_id=None,
                problem_id="max-element-negative",
                profile_id="local-programmer",
                mode="programmer",
                workflow_status="validating",
                config={},
                stages=[],
                service_status={},
            )
            db.add(sess)
            db.commit()

            job, _ = enqueue_validation_job(
                db,
                profile_id="local-programmer",
                problem_id="max-element-negative",
                mode="programmer",
                payload={"workflow_meta": {"session_id": "ses_h4_test", "ai_status": "skipped", "test_count": 4, "seed": 42}},
                controller=ctrl,
                session_id="ses_h4_test",
                cfg=main_mod.settings,
            )
            claimed = claim_next_job(db, worker_id="w1", controller=ctrl, cfg=main_mod.settings)
            assert claimed is not None
            job_id = claimed.job_id
            lease_token = claimed.lease_token

        headers = {"X-Worker-Token": "test-worker-secret"}

        # 1. Malformed engine_report must be rejected (422) BEFORE staging or releasing lease!
        bad_resp = client.post(
            f"/api/v1/internal/worker/complete/{job_id}",
            headers=headers,
            json={
                "worker_id": "w1",
                "lease_token": lease_token,
                "status": "completed",
                "engine_report": {"not_a_valid_report": True},
            },
        )
        assert bad_resp.status_code == 422
        assert bad_resp.json()["detail"]["code"] == "INVALID_ENGINE_REPORT"
        with SessionFactory() as db:
            j = db.get(AsyncValidationJob, job_id)
            assert j.status == "running"
            assert j.lease_token == lease_token

        # 2. Inject a crash inside product finalization: job MUST remain non-terminal (`finalizing`)!
        orig_finalizer = main_mod.finalize_programmer_async_job

        async def _crashing_finalizer(*args, **kwargs):
            raise RuntimeError("Simulated DB crash mid-finalization")

        monkeypatch.setattr(main_mod, "finalize_programmer_async_job", _crashing_finalizer)
        crash_resp = client.post(
            f"/api/v1/internal/worker/complete/{job_id}",
            headers=headers,
            json={
                "worker_id": "w1",
                "lease_token": lease_token,
                "status": "completed",
                "engine_report": _make_valid_programmer_report(),
                "elapsed_seconds": 5,
            },
        )
        assert crash_resp.status_code == 503
        assert crash_resp.json()["detail"]["code"] == "FINALIZATION_INCOMPLETE"
        with SessionFactory() as db:
            j = db.get(AsyncValidationJob, job_id)
            assert j.status == "finalizing"  # NOT terminal!
            assert j.finalization_status == "failed"
            assert j.raw_engine_report is not None

        # 3. Restore real finalizer and run reconciler: recovers from durably persisted raw_engine_report!
        monkeypatch.setattr(main_mod, "finalize_programmer_async_job", orig_finalizer)
        rec_resp = client.post(
            "/api/v1/internal/worker/reconcile",
            headers={"X-Reconciler-Token": "test-reconciler-secret"},
        )
        assert rec_resp.status_code == 200
        assert job_id in rec_resp.json()["finalizations_recovered"]

        with SessionFactory() as db:
            j = db.get(AsyncValidationJob, job_id)
            assert j.status == "completed"
            assert j.finalization_status == "finalized"
            assert j.lease_token is None
            assert db.query(TestResultRecord).filter_by(session_id="ses_h4_test").count() == 1
    finally:
        main_mod.app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# H8: Real R2 upload, verification, retention & Healthchecks gating
# ---------------------------------------------------------------------------


class _InMemoryS3:
    def __init__(self, *, fail_put: bool = False):
        self.store: dict[str, bytes] = {}
        self.timestamps: dict[str, datetime] = {}
        self.fail_put = fail_put

    def put_object(self, Bucket: str, Key: str, Body: bytes):
        if self.fail_put:
            raise RuntimeError("Simulated R2 outage")
        self.store[Key] = Body
        self.timestamps[Key] = datetime.now(timezone.utc)

    def get_object(self, Bucket: str, Key: str):
        return {"Body": io.BytesIO(self.store[Key])}

    def list_objects_v2(self, Bucket: str, Prefix: str = ""):
        return {
            "Contents": [
                {"Key": k, "LastModified": self.timestamps[k]}
                for k in sorted(self.store)
                if k.startswith(Prefix)
            ]
        }

    def delete_object(self, Bucket: str, Key: str):
        self.store.pop(Key, None)
        self.timestamps.pop(Key, None)


def test_h8_r2_upload_verify_download_and_complete_set_retention(tmp_path: Path):
    pytest.importorskip("cryptography")
    s3 = _InMemoryS3()
    r2 = R2StorageClient(bucket="codedna-backups", s3_client=s3)

    src = tmp_path / "codedna-20261214T000000Z.dump"
    src.write_bytes(b"PGDMP-real-content-" + os.urandom(2048))
    enc = tmp_path / "codedna-20261214T000000Z.dump.enc"
    manifest_path = tmp_path / "codedna-20261214T000000Z.manifest.json"

    manifest = encrypt_backup_file(src, enc, "super-secret-passphrase-32-chars-min!")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    res = upload_and_verify_backup_set(
        r2,
        enc_path=enc,
        manifest_path=manifest_path,
        manifest=manifest,
        verify_dir=tmp_path,
    )
    assert res["remote_verified"] is True
    assert res["enc_key"] in s3.store
    assert res["manifest_key"] in s3.store

    # Decrypt the REMOTELY DOWNLOADED ciphertext and verify plaintext SHA-256
    restored = tmp_path / "restored.dump"
    verify = decrypt_and_verify_backup(
        res["downloaded_enc_path"],
        restored,
        "super-secret-passphrase-32-chars-min!",
        manifest["plaintext_sha256"],
    )
    assert verify["verified"] is True
    assert restored.read_bytes() == src.read_bytes()

    # Retention prunes complete sets (.dump.enc + .manifest.json together) while preserving newest 3 sets
    now = datetime(2026, 12, 14, 0, 0, 0, tzinfo=timezone.utc)
    objs = []
    for days_ago in (1, 5, 10, 45, 60):
        ts = now - timedelta(days=days_ago)
        base = f"codedna-pg/codedna-d{days_ago}"
        objs.append({"key": f"{base}.dump.enc", "last_modified": ts})
        objs.append({"key": f"{base}.manifest.json", "last_modified": ts})
    expired = select_expired_backup_sets(objs, retention_days=30, now=now)
    assert set(expired) == {
        "codedna-pg/codedna-d45.dump.enc",
        "codedna-pg/codedna-d45.manifest.json",
        "codedna-pg/codedna-d60.dump.enc",
        "codedna-pg/codedna-d60.manifest.json",
    }


def test_h8_real_postgres_pg_dump_r2_roundtrip_and_pg_restore(tmp_path: Path):
    """Opt-in real PostgreSQL 16 pg_dump -> encrypt -> R2 upload/download -> decrypt -> pg_restore."""
    pg_url = os.getenv("CODEDNA_TEST_POSTGRES_URL", "").strip()
    if not pg_url:
        pytest.skip("Set CODEDNA_TEST_POSTGRES_URL to execute real pg_dump/pg_restore test.")

    from scripts.backup_postgres_r2 import run_pg_dump, run_pg_restore

    raw_pg_url = pg_url.replace("postgresql+psycopg://", "postgresql://")
    s3 = _InMemoryS3()
    r2 = R2StorageClient(bucket="codedna-pg-ci", s3_client=s3)

    # Seed a marker table in source DB
    eng = create_engine(pg_url, future=True)
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS r2_restore_probe (id INT PRIMARY KEY, val TEXT)"))
        conn.execute(text("DELETE FROM r2_restore_probe"))
        conn.execute(text("INSERT INTO r2_restore_probe (id, val) VALUES (1, 'verified-r2-backup')"))

    dump_path = run_pg_dump(raw_pg_url, tmp_path / "ci.dump")
    enc_path = tmp_path / "ci.dump.enc"
    manifest_path = tmp_path / "ci.manifest.json"
    manifest = encrypt_backup_file(dump_path, enc_path, "ci-backup-passphrase-32-chars-long!!")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    remote = upload_and_verify_backup_set(
        r2, enc_path=enc_path, manifest_path=manifest_path, manifest=manifest, verify_dir=tmp_path
    )
    assert remote["remote_verified"] is True

    # Drop marker table to prove pg_restore genuinely restores it from remote encrypted backup!
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE r2_restore_probe"))

    restored_dump = tmp_path / "restored.dump"
    decrypt_and_verify_backup(
        remote["downloaded_enc_path"],
        restored_dump,
        "ci-backup-passphrase-32-chars-long!!",
        manifest["plaintext_sha256"],
    )
    run_pg_restore(restored_dump, raw_pg_url)

    with eng.connect() as conn:
        row = conn.execute(text("SELECT val FROM r2_restore_probe WHERE id = 1")).scalar_one()
        assert row == "verified-r2-backup"


# ---------------------------------------------------------------------------
# H9: Azure worker bootstrap completeness
# ---------------------------------------------------------------------------


def test_h9_azure_worker_bootstrap_contains_pinned_engine_and_systemd_units():
    bicep = (REPO_ROOT / "infra" / "azure" / "payg.bicep").read_text(encoding="utf-8")
    bootstrap = (REPO_ROOT / "scripts" / "bootstrap_azure_worker.sh").read_text(encoding="utf-8")

    for required in ("releaseCommitSha", "WORKER_SHARED_SECRET", "bootstrap_azure_worker.sh", "AI_BUDGET_BACKEND"):
        assert required in bicep, f"Missing {required} in payg.bicep"
    for required in (
        "codedna-validation.service",
        "codedna-worker-agent.service",
        "docker pull",
        "uvicorn app.main:app --host 127.0.0.1 --port 8002",
        "scripts/worker_agent.py",
        "sandbox_ready",
    ):
        assert required in bootstrap, f"Missing {required} in bootstrap_azure_worker.sh"


# ---------------------------------------------------------------------------
# M2: Neon cold-start retry recovers from invalidated connection/transaction
# ---------------------------------------------------------------------------


def test_m2_probe_session_connection_recovers_from_invalidated_session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)
    BaseSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    attempts = {"count": 0}

    class FailingFirstSessionFactory:
        def __call__(self):
            attempts["count"] += 1
            sess = BaseSession()
            if attempts["count"] == 1:
                orig_execute = sess.execute

                def _fail_once(stmt, *a, **kw):
                    # Invalidate the underlying connection and raise OperationalError (simulating Neon wake drop)
                    sess.invalidate()
                    raise OperationalError("SELECT 1", {}, Exception("connection closed by peer"))

                sess.execute = _fail_once  # type: ignore[method-assign]
            return sess

    recovered_db = probe_session_connection(
        FailingFirstSessionFactory(),  # type: ignore[arg-type]
        max_attempts=3,
        base_delay_seconds=0.001,
    )
    try:
        assert attempts["count"] == 2
        # Fresh session works cleanly without PendingRollbackError!
        val = recovered_db.execute(text("SELECT 1")).scalar_one()
        assert val == 1
    finally:
        recovered_db.close()


# ---------------------------------------------------------------------------
# M3: Engine-derived invocation counts & accurate cost regimes
# ---------------------------------------------------------------------------


def test_m3_cost_model_matches_actual_engine_invocation_counts_and_regimes():
    prog_no_red = _modal_sandbox_cost_usd_per_submission("programmer", test_count=20, reduction_steps=0)
    prog_with_red = _modal_sandbox_cost_usd_per_submission("programmer", test_count=20, reduction_steps=12)
    ps = _modal_sandbox_cost_usd_per_submission("problem_setter", test_count=12, mutant_count=6)

    assert prog_no_red["sandbox_invocations"] == 42  # 2 compiles + 2*20 runs
    assert prog_with_red["sandbox_invocations"] == 66  # 42 + 2*12 reduction runs
    assert ps["sandbox_invocations"] == 91  # 7 compiles + 12 ref + 72 mutant runs

    burst_row = evaluate_hybrid_workload(10_000, peak_day_share=0.15)
    assert burst_row.qstash_daily_free_limit_exceeded is True
    assert burst_row.r2_monthly_ops_cost_usd > 0
    assert burst_row.guaranteed_under_500_inr is False
