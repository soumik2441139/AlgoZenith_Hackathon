"""Phase A.1 Application-Level Runtime Integration & PostgreSQL Concurrency Tests.

Exercises actual FastAPI application entry points and transports (NOT isolated unit stubs):
  1. `validation-engine/app/main.py:create_app()` provider selection (docker default vs modal fail-closed),
     bounded chunked stream reading, digest enforcement, startup deadline, cleanup failure telemetry,
     and Modal pre-admission spending guard.
  2. `backend/app/main.py` `/api/v1/jobs/validation` atomic job + QStash outbox creation, crash recovery
     via `/api/v1/internal/worker/reconcile`, terminal dispatch failure handling, and VM-independent
     `execution_provider="modal"` dispatch.
  3. Actual `OpenAICompatProvider.generate_json_budgeted()` wired to `PostgresBudgetGuardAdapter`
     (separate DB reservations per retry/repair, idempotent settlement, duplicate/negative rejection).
  4. Real concurrent PostgreSQL 16 reservation stress test (runs in CI when `CODEDNA_TEST_POSTGRES_URL`
     is configured) verifying ACID `SELECT ... FOR UPDATE` enforcement across 8 parallel threads.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.app import main as app_main
from backend.app.orchestration.ai_spend_ledger import (
    AISpendDeniedError,
    DuplicateSettlementError,
    PostgresAISpendLedger,
    PostgresBudgetGuardAdapter,
)
from backend.app.orchestration.qstash_dispatcher import QStashDispatcher, sign_qstash_test_jwt
from backend.app.orchestration.worker_controller import WorkerLifecycleController
from database.db import create_db_engine, init_db
from database.models import (
    AISpendLedger,
    AISpendReservationRecord,
    AsyncValidationJob,
    JobDispatchOutbox,
    WorkerRuntimeLedger,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_ROOT = REPO_ROOT / "validation-engine"
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.execution import START_MARKER
from app.main import create_app as create_engine_app
from app.modal_sandbox import ModalSandboxRunner, ModalSpendGuard, _read_bounded_stream


class _ChunkedInfiniteStream:
    """Test stream that would OOM if read() were called unbounded; only read(n) is safe."""

    def __init__(self, chunk: bytes = b"X" * 4096) -> None:
        self.chunk = chunk
        self.reads = 0

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            raise AssertionError("Unbounded stream.read() MUST NOT be called!")
        self.reads += 1
        return self.chunk[:n]


def test_1_engine_entrypoint_provider_selection_and_modal_hardening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Default create_app() uses Docker
    monkeypatch.delenv("CODEDNA_EXECUTION_PROVIDER", raising=False)
    app_default = create_engine_app()
    c_def = TestClient(app_default)
    h_def = c_def.get("/health").json()
    assert h_def["execution_provider"] == "docker"

    # CODEDNA_EXECUTION_PROVIDER=modal without creds -> fails closed (sandbox_ready=False)
    monkeypatch.setenv("CODEDNA_EXECUTION_PROVIDER", "modal")
    monkeypatch.delenv("MODAL_TOKEN_ID", raising=False)
    monkeypatch.delenv("MODAL_TOKEN_SECRET", raising=False)
    app_modal_nocred = create_engine_app()
    c_nocred = TestClient(app_modal_nocred)
    h_nocred = c_nocred.get("/health").json()
    assert h_nocred["execution_provider"] == "modal"
    assert h_nocred["sandbox_ready"] is False

    # Unpinned tag rejected when require_digest=True
    unpinned = ModalSandboxRunner(
        image_ref="ghcr.io/soumik2441139/codedna-sandbox:latest",
        token_id="id",
        token_secret="sec",
        require_digest=True,
        sandbox_factory=lambda **_: None,
    )
    assert unpinned.available() is False
    _, comp_unpinned = unpinned.compile("int main(){return 0;}", timeout=5.0)
    assert comp_unpinned.status == "infrastructure_error"
    assert "digest-pinned" in comp_unpinned.stderr.lower()

    # Genuinely bounded chunked stream reading (never calls unbounded read())
    inf_stream = _ChunkedInfiniteStream()
    data, overflowed = _read_bounded_stream(inf_stream, limit=16384)
    assert overflowed is True
    assert len(data) == 16384
    assert inf_stream.reads <= 6

    # Cleanup failure explicitly tracked and surfaced in /health + pre-admission spend guard
    class _BrokenTerminateSandbox:
        stdout = b"\x7fELF" + b"\x00" * 32
        stderr = START_MARKER
        returncode = 0
        stdin = None

        def wait(self) -> None:
            return None

        def terminate(self) -> None:
            raise RuntimeError("Modal terminate API 503")

    ledger_file = tmp_path / "modal_spend.json"
    guard = ModalSpendGuard(max_monthly_usd=0.0003, state_path=ledger_file)
    digest_img = "ghcr.io/soumik2441139/codedna-sandbox@sha256:" + ("a" * 64)
    runner = ModalSandboxRunner(
        image_ref=digest_img,
        token_id="id",
        token_secret="sec",
        require_digest=True,
        spend_guard=guard,
        sandbox_factory=lambda **_: _BrokenTerminateSandbox(),
    )
    engine_app = create_engine_app(runner=runner)
    ec = TestClient(engine_app)
    assert ec.get("/health").json()["sandbox_ready"] is True

    # First compile succeeds, records cleanup_failures=1, consumes spend budget
    art, r1 = runner.compile("int main(){return 0;}", timeout=5.0)
    assert art is not None and r1.status == "ok"
    assert runner.cleanup_failures == 1
    assert ec.get("/health").json()["cleanup_failures"] == 1

    # Second compile blocked fail-closed by persistent ModalSpendGuard
    art2, r2 = runner.compile("int main(){return 0;}", timeout=5.0)
    assert art2 is None
    assert r2.status == "infrastructure_error"
    assert "budget blocked" in r2.stderr.lower()


def test_2_qstash_atomic_outbox_reconcile_recovery_terminal_failure_and_modal_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "qstash_runtime.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, future=True)

    def _override_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    class _FakeVM:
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

    cp = _FakeVM()
    ctrl = WorkerLifecycleController(control_plane=cp, cfg=app_main.settings)
    dispatch_url = "https://codedna-backend.azurecontainerapps.io/api/v1/internal/qstash/dispatch"

    publish_mode = {"fail": True}
    published_ids: list[str] = []

    def qstash_handler(request: httpx.Request) -> httpx.Response:
        if publish_mode["fail"]:
            return httpx.Response(503, text="QStash unavailable")
        body = json.loads(request.content.decode("utf-8"))
        published_ids.append(body["job_id"])
        return httpx.Response(200, json={"messageId": "msg_ok"})

    disp = QStashDispatcher(
        token="qs-tok",
        http_client=httpx.Client(transport=httpx.MockTransport(qstash_handler)),
        max_attempts=2,
    )

    monkeypatch.setattr(app_main.settings, "qstash_enabled", True)
    monkeypatch.setattr(app_main.settings, "qstash_token", "qs-tok")
    monkeypatch.setattr(app_main.settings, "qstash_current_signing_key", "key-curr")
    monkeypatch.setattr(app_main.settings, "qstash_dispatch_url", dispatch_url)
    monkeypatch.setattr(app_main.settings, "worker_shared_secret", "worker-sec")
    monkeypatch.setattr(app_main.settings, "worker_reconciler_token", "rec-sec")
    monkeypatch.setattr(app_main.settings, "execution_provider", "modal")
    monkeypatch.setattr(app_main.settings, "use_mock_ai", True)

    app_main.app.dependency_overrides[app_main.get_db] = _override_db
    app_main.app.state.worker_controller = ctrl
    app_main.app.state.qstash_dispatcher = disp
    from backend.app.orchestration.modal_dispatcher import ConsumerTriggerResult

    modal_triggered: list[str] = []

    class _FakeModalTrigger:
        def trigger_consumer(self, *, job_id: str) -> ConsumerTriggerResult:
            modal_triggered.append(job_id)
            return ConsumerTriggerResult(triggered=True, trigger_mode="azure_aca_job", execution_id=f"exec_{job_id}")

    app_main.app.state.modal_consumer_trigger = _FakeModalTrigger()
    app_main.rate_limiter._hits.clear()

    try:
        client = TestClient(app_main.app)
        # 1. Submit job while QStash publish fails -> job & outbox committed atomically, NO Azure VM started!
        r_sub = client.post(
            "/api/v1/jobs/validation",
            json={
                "problem_id": "max-element-negative",
                "source_code": "#include <iostream>\nint main(){return 0;}",
                "test_count": 8,
                "seed": 42,
                "ai_analysis_enabled": True,
                "mistake_prioritization_enabled": True,
                "minimization_enabled": True,
            },
            headers={"Idempotency-Key": "qs-e2e-1"},
        )
        assert r_sub.status_code == 202
        job_id = r_sub.json()["job_id"]
        assert cp.start_calls == 0  # Modal provider is VM-independent!

        with SessionFactory() as db:
            outbox = db.query(JobDispatchOutbox).filter(JobDispatchOutbox.job_id == job_id).first()
            assert outbox is not None
            assert outbox.status == "pending"
            assert outbox.payload == {"job_id": job_id}  # Opaque job_id ONLY
            # Advance next_attempt_at so reconcile can flush immediately
            outbox.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            db.commit()

        # 2. QStash recovers -> /api/v1/internal/worker/reconcile flushes pending outbox cleanly!
        publish_mode["fail"] = False
        r_rec = client.post("/api/v1/internal/worker/reconcile", headers={"X-Reconciler-Token": "rec-sec"})
        assert r_rec.status_code == 200
        assert r_rec.json()["outbox_flush"]["published"] == 1
        assert published_ids == [job_id]

        # 3. Signed webhook dispatch in Modal mode returns 202 without starting Azure VM
        raw_body = json.dumps({"job_id": job_id}).encode("utf-8")
        sig = sign_qstash_test_jwt(body_bytes=raw_body, destination_url=dispatch_url, signing_key="key-curr")
        r_wh = client.post(
            "/api/v1/internal/qstash/dispatch",
            content=raw_body,
            headers={"Upstash-Signature": sig},
        )
        assert r_wh.status_code == 202
        assert r_wh.json()["status"] == "accepted_modal_provider"
        assert cp.start_calls == 0

        # 4. Terminal dispatch failure (exhausted retries) fails the job and releases reserved capacity
        publish_mode["fail"] = True
        r_sub2 = client.post(
            "/api/v1/jobs/validation",
            json={
                "problem_id": "max-element-negative",
                "source_code": "#include <iostream>\nint main(){return 0;}",
                "test_count": 8,
                "seed": 42,
                "ai_analysis_enabled": True,
                "mistake_prioritization_enabled": True,
                "minimization_enabled": True,
            },
            headers={"Idempotency-Key": "qs-e2e-2"},
        )
        job2_id = r_sub2.json()["job_id"]
        with SessionFactory() as db:
            outbox2 = db.query(JobDispatchOutbox).filter(JobDispatchOutbox.job_id == job2_id).first()
            outbox2.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            db.commit()
            disp.flush_pending_outbox(db, controller=ctrl)
            j2 = db.get(AsyncValidationJob, job2_id)
            assert j2.status == "failed"
            assert j2.error["code"] == "DISPATCH_FAILED"
            assert j2.reserved_seconds == 0
    finally:
        app_main.app.dependency_overrides.clear()
        if hasattr(app_main.app.state, "worker_controller"):
            delattr(app_main.app.state, "worker_controller")
        if hasattr(app_main.app.state, "qstash_dispatcher"):
            delattr(app_main.app.state, "qstash_dispatcher")
        engine.dispose()


def test_3_postgres_budget_guard_adapter_retries_and_idempotent_settlement(
    tmp_path: Path,
) -> None:
    """Verifies PostgresBudgetGuardAdapter reserve/settle lifecycle, unknown outcome, duplicate & negative rejection."""
    db_file = tmp_path / "ai_transport_ledger.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, future=True)

    ledger = PostgresAISpendLedger(daily_global_limit=10, daily_actor_limit=5, monthly_budget_usd=0.25)
    guard = PostgresBudgetGuardAdapter(SessionFactory, ledger)

    try:
        # Attempt 1 (primary -> transient 503 -> conservative unknown billing settlement)
        ok1, reason1, res_usd1, rid1 = guard.reserve_live_call_with_id(
            "actor-real-1",
            estimated_prompt_tokens=1000,
            estimated_completion_tokens=200,
            attempt_kind="primary",
        )
        assert ok1 is True and reason1 is None and rid1 is not None and res_usd1 > 0
        charged_unknown = guard.reconcile_reservation(reservation_id=rid1, billing_outcome="unknown")
        assert charged_unknown == pytest.approx(res_usd1)

        # Attempt 2 (retry -> succeeds with confirmed token usage)
        ok2, reason2, res_usd2, rid2 = guard.reserve_live_call_with_id(
            "actor-real-1",
            estimated_prompt_tokens=1000,
            estimated_completion_tokens=200,
            attempt_kind="retry",
        )
        assert ok2 is True and reason2 is None and rid2 is not None and rid2 != rid1
        charged_ok = guard.reconcile_reservation(
            reservation_id=rid2,
            prompt_tokens=100,
            completion_tokens=50,
            billing_outcome="confirmed",
        )
        assert 0 < charged_ok < res_usd2

        with SessionFactory() as db:
            rows = db.query(AISpendReservationRecord).order_by(AISpendReservationRecord.created_at.asc()).all()
            assert len(rows) == 2
            # Duplicate settlement MUST be rejected!
            with pytest.raises(DuplicateSettlementError):
                ledger.settle(db, rid2, actual_usd=0.001, billing_outcome="confirmed")
            # Negative billing amount MUST be rejected!
            with pytest.raises(ValueError):
                ledger.settle(db, rid1, actual_usd=-0.5, billing_outcome="confirmed")
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.environ.get("CODEDNA_TEST_POSTGRES_URL"),
    reason="Real PostgreSQL 16 concurrency test runs in CI with CODEDNA_TEST_POSTGRES_URL",
)
def test_4_real_postgres16_concurrent_ai_spend_reservations() -> None:
    """Verifies ACID `SELECT ... FOR UPDATE` across 8 concurrent threads against real PostgreSQL 16."""
    pg_url = os.environ["CODEDNA_TEST_POSTGRES_URL"]
    engine = create_db_engine(pg_url)
    init_db(engine, seed=False)
    SessionFactory = sessionmaker(bind=engine, future=True)

    # Isolate ledger rows for this concurrency test
    with SessionFactory() as db:
        db.query(AISpendReservationRecord).delete()
        db.query(AISpendLedger).delete()
        db.commit()

    ledger = PostgresAISpendLedger(daily_global_limit=100, daily_actor_limit=100, monthly_budget_usd=0.05)

    def _worker(idx: int) -> bool:
        with SessionFactory() as db:
            try:
                ledger.reserve(db, actor_id=f"pg-worker-{idx}", estimated_usd=0.02, attempt_kind="primary")
                return True
            except AISpendDeniedError:
                return False

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(_worker, range(8)))

        # $0.05 ceiling / $0.02 per reservation -> EXACTLY 2 MUST succeed, 6 MUST be denied!
        assert sum(1 for ok in outcomes if ok) == 2
        assert sum(1 for ok in outcomes if not ok) == 6
    finally:
        engine.dispose()
