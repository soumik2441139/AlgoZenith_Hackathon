"""Modal runtime accounting regression from the isolated staging 503 admission failure."""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from backend.app.config.settings import Settings
from backend.app.orchestration.job_queue import (
    cancel_job,
    claim_next_job,
    commit_job_finalization,
    enqueue_validation_job,
    stage_job_completion,
)
from backend.app.orchestration.worker_controller import BudgetExhaustedError, WorkerLifecycleController
from database.db import create_db_engine, init_db
from database.models import WorkerRuntimeLedger


class NoVM:
    def get_power_state(self):
        raise AssertionError("Modal must not inspect an Azure VM")

    def start_vm(self):
        raise AssertionError("Modal must not start an Azure VM")

    def deallocate_vm(self):
        raise AssertionError("Modal must not deallocate an Azure VM")

    def is_sandbox_ready(self):
        raise AssertionError("Modal claim must not probe an Azure VM")


class Trigger:
    def trigger_consumer(self, *, job_id):
        return None


@pytest.fixture
def modal_db(tmp_path):
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'modal_accounting.db').as_posix()}")
    init_db(engine)
    try:
        yield sessionmaker(bind=engine, future=True)
    finally:
        engine.dispose()


def _controller(*, daily=7200, monthly=198000, pool_id="default"):
    cfg = Settings(execution_provider="modal", payg_mode=True, qstash_enabled=False,
                   worker_max_daily_runtime_seconds=daily,
                   worker_max_monthly_runtime_seconds=monthly,
                   async_job_reserve_seconds=180)
    return WorkerLifecycleController(control_plane=NoVM(), cfg=cfg, pool_id=pool_id)


def test_staging_five_hour_idle_gap_does_not_exhaust_budget(modal_db):
    """Complete one Modal job, idle five hours, then admit another job."""
    t0 = datetime(2026, 12, 15, 15, 50, 50, tzinfo=timezone.utc)
    ctrl = _controller()
    with modal_db() as db:
        assert ctrl.reserve_admission_capacity(db, now=t0) == 180
        ctrl.record_activity(db, now=t0)  # claim
        finished = t0 + timedelta(seconds=18)
        ctrl.release_reserved_capacity(db, reserved_seconds=180, now=finished)
        ctrl.record_activity(db, elapsed_seconds=18, now=finished)  # completion
        db.commit()
        ledger = db.get(WorkerRuntimeLedger, "default")
        assert ledger.daily_runtime_seconds == 18
        assert ledger.reserved_runtime_seconds == 0

        # The previous VM path left a billing cursor and projected >18,000s here.
        next_job_at = finished + timedelta(hours=5, seconds=20)
        ctrl.check_admission_budget(db, now=next_job_at)
        assert ctrl.reserve_admission_capacity(db, now=next_job_at) == 180
        db.commit()
        db.refresh(ledger)
        assert ledger.daily_runtime_seconds == 18
        assert ledger.monthly_runtime_seconds == 18
        assert ledger.reserved_runtime_seconds == 180
        assert ledger.vm_state == "deallocated"
        assert ledger.last_billed_at is None


def test_modal_runtime_rollover_and_real_daily_monthly_limits(modal_db):
    ctrl = _controller(daily=100, monthly=150)
    with modal_db() as db:
        jan = datetime(2027, 1, 1, 0, 0, 20, tzinfo=timezone.utc)
        ctrl.record_activity(db, elapsed_seconds=30, now=jan)
        db.commit()
        ledger = db.get(WorkerRuntimeLedger, "default")
        assert (ledger.day_utc, ledger.month_utc) == ("2027-01-01", "2027-01")
        assert (ledger.daily_runtime_seconds, ledger.monthly_runtime_seconds) == (20, 20)

        # Separate concurrent completion accounting adds rather than replacing
        # the first completion's portion after midnight.
        ctrl.record_activity(db, elapsed_seconds=60, now=jan + timedelta(seconds=60))
        db.commit()
        assert (ledger.daily_runtime_seconds, ledger.monthly_runtime_seconds) == (80, 80)
        with pytest.raises(BudgetExhaustedError, match="Daily"):
            ctrl.reserve_admission_capacity(db, reserve_seconds=21, now=jan + timedelta(seconds=61))
        db.rollback()

        feb = datetime(2027, 2, 1, 0, 0, 10, tzinfo=timezone.utc)
        ctrl.record_activity(db, elapsed_seconds=30, now=feb)
        db.commit()
        assert (ledger.day_utc, ledger.month_utc) == ("2027-02-01", "2027-02")
        assert (ledger.daily_runtime_seconds, ledger.monthly_runtime_seconds) == (10, 10)
        ctrl.record_activity(db, elapsed_seconds=90, now=feb + timedelta(seconds=90))
        db.commit()
        assert (ledger.daily_runtime_seconds, ledger.monthly_runtime_seconds) == (100, 100)
        with pytest.raises(BudgetExhaustedError, match="Daily"):
            ctrl.check_admission_budget(db, reserve_seconds=1, now=feb + timedelta(seconds=91))
        db.rollback()

        # New UTC day rolls daily capacity, retaining the current month's spend.
        next_day = feb + timedelta(days=1)
        ctrl.check_admission_budget(db, reserve_seconds=50, now=next_day)
        with pytest.raises(BudgetExhaustedError, match="Monthly"):
            ctrl.check_admission_budget(db, reserve_seconds=51, now=next_day)


def test_modal_terminal_paths_release_reservations(modal_db):
    ctrl = _controller()
    with modal_db() as db:
        for status in ("completed", "failed"):
            job, created = enqueue_validation_job(
                db, profile_id="local-programmer", problem_id="max-element-negative",
                mode="programmer", payload={}, controller=ctrl, cfg=ctrl.cfg,
                modal_trigger=Trigger(), idempotency_key=uuid.uuid4().hex,
            )
            assert created and job.reserved_seconds == 180
            claimed = claim_next_job(db, worker_id="modal-test", controller=ctrl, cfg=ctrl.cfg)
            assert claimed.job_id == job.job_id
            staged = stage_job_completion(db, job_id=job.job_id, worker_id="modal-test",
                                          lease_token=claimed.lease_token, final_status=status,
                                          cfg=ctrl.cfg)
            assert staged.status == "finalizing"
            done = commit_job_finalization(db, job_id=job.job_id, worker_id="modal-test",
                                           lease_token=claimed.lease_token, controller=ctrl,
                                           elapsed_seconds=12)
            assert done.status == status and done.reserved_seconds == 0
            assert done.finalization_status == "finalized"

        queued, _ = enqueue_validation_job(
            db, profile_id="local-programmer", problem_id="max-element-negative",
            mode="programmer", payload={}, controller=ctrl, cfg=ctrl.cfg,
            modal_trigger=Trigger(), idempotency_key=uuid.uuid4().hex,
        )
        cancelled = cancel_job(db, job_id=queued.job_id, profile_id="local-programmer", controller=ctrl)
        assert cancelled.status == "cancelled" and cancelled.reserved_seconds == 0
        ledger = db.get(WorkerRuntimeLedger, "default")
        assert ledger.reserved_runtime_seconds == 0
        assert ledger.daily_runtime_seconds >= 24
        assert ledger.last_billed_at is None


def test_stale_modal_reconcile_is_idempotent_and_emergency_stop_remains_enforced(modal_db):
    t0 = datetime(2026, 12, 15, 15, 51, 8, tzinfo=timezone.utc)
    ctrl = _controller()
    with modal_db() as db:
        ledger = ctrl._lock_ledger_row(db, t0)
        ledger.vm_state = "running"
        ledger.last_billed_at = t0
        ledger.daily_runtime_seconds = 18
        ledger.monthly_runtime_seconds = 18
        ledger.reserved_runtime_seconds = 180
        ledger.emergency_stop = True
        db.commit()

        for _ in range(2):
            result = ctrl.reconcile(db, now=t0 + timedelta(hours=5))
            assert result["action"] == "noop_modal_provider"
            db.refresh(ledger)
            assert (ledger.daily_runtime_seconds, ledger.monthly_runtime_seconds,
                    ledger.reserved_runtime_seconds) == (18, 18, 180)
            assert ledger.vm_state == "deallocated" and ledger.last_billed_at is None
        with pytest.raises(BudgetExhaustedError, match="emergency stop"):
            ctrl.reserve_admission_capacity(db, now=t0 + timedelta(hours=5))
        db.rollback()
        decision = ctrl.set_emergency_stop(db, True, now=t0 + timedelta(hours=5))
        assert decision.vm_state == "deallocated"


@pytest.mark.skipif(not os.getenv("CODEDNA_TEST_POSTGRES_URL"),
                    reason="PostgreSQL 16 row-lock integration runs in CI")
def test_postgres_concurrent_modal_admissions_respect_one_remaining_slot():
    engine = create_db_engine(os.environ["CODEDNA_TEST_POSTGRES_URL"])
    init_db(engine, seed=False)
    sessions = sessionmaker(bind=engine, future=True)
    pool_id = "modal-test-" + uuid.uuid4().hex[:12]
    ctrl = _controller(daily=180, monthly=180, pool_id=pool_id)
    with sessions() as db:
        ctrl.check_admission_budget(db, now=datetime.now(timezone.utc))
        db.commit()

    barrier = threading.Barrier(4)

    def reserve(_):
        # Independent controller instances have independent process locks;
        # only the PostgreSQL ledger row lock can serialize these admissions.
        contender = _controller(daily=180, monthly=180, pool_id=pool_id)
        with sessions() as db:
            barrier.wait(timeout=10)
            try:
                contender.reserve_admission_capacity(db, reserve_seconds=180)
                db.commit()
                return True
            except BudgetExhaustedError:
                db.rollback()
                return False

    try:
        with ThreadPoolExecutor(max_workers=4) as workers:
            outcomes = list(workers.map(reserve, range(4)))
        assert outcomes.count(True) == 1
        with sessions() as db:
            ledger = db.get(WorkerRuntimeLedger, pool_id)
            assert ledger.reserved_runtime_seconds == 180
            assert ledger.daily_runtime_seconds == 0
    finally:
        engine.dispose()
