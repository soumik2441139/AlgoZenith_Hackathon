"""Performance V2 backend & AI tests: Phase 4 Async Minimization + Phase 5 Evidence-Driven AI."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

REPO_ROOT = Path(__file__).resolve().parents[2]
for p in (str(REPO_ROOT), str(REPO_ROOT / "ai-service")):
    if p not in sys.path:
        sys.path.insert(0, p)

from backend.app.config.settings import Settings
from backend.app.orchestration.async_minimization import (
    apply_minimization_result,
    schedule_async_minimization,
)
from backend.app.orchestration.job_queue import claim_next_job
from backend.app.orchestration.worker_controller import WorkerLifecycleController
from backend.app.orchestration.modal_dispatcher import ConsumerTriggerResult
from database.db import init_db
from database.models import Profile, TestResultRecord, ValidationSession


class _StubModalTrigger:
    def __init__(self) -> None:
        self.triggered: list[str] = []

    def trigger_consumer(self, *, job_id: str) -> ConsumerTriggerResult:
        self.triggered.append(job_id)
        return ConsumerTriggerResult(triggered=True, trigger_mode="azure_aca_job", execution_id=f"exec_{job_id}")


def _make_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    init_db(engine, seed=True)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def test_phase4_async_minimization_preserves_original_enforces_fencing_and_never_flips_verdict():
    SessionFactory = _make_session_factory()
    cfg = Settings(payg_mode=True, execution_provider="modal", worker_shared_secret="sec")
    ctrl = WorkerLifecycleController(cfg=cfg)
    original_in = "5\n-10 -20 -30 -40 -50\n"

    with SessionFactory() as db:
        db.add(Profile(profile_id="p_min_1", display_name="Min Tester"))
        db.add(
            ValidationSession(
                session_id="ses_min_1",
                problem_id="max-element-negative",
                profile_id="p_min_1",
                mode="programmer",
                workflow_status="completed",
                verdict="verified_failure_found",
                summary_metrics={"tests_failed": 1},
            )
        )
        db.add(
            TestResultRecord(
                session_id="ses_min_1",
                test_id="t1",
                strategy_id="all_negative",
                input_data=original_in,
                expected_output="-10\n",
                actual_output="0\n",
                verdict="fail",
                execution_status="wrong_answer",
                counterexample={"original_input": original_in, "reduced_input": original_in, "reduction_succeeded": False},
            )
        )
        db.commit()

        trigger = _StubModalTrigger()
        job, created = schedule_async_minimization(
            db,
            session_id="ses_min_1",
            profile_id="p_min_1",
            problem_id="max-element-negative",
            original_input=original_in,
            source_code="int main(){return 0;}",
            failure_outcome="wrong_answer",
            controller=ctrl,
            cfg=cfg,
            modal_trigger=trigger,
        )
        assert created is True
        assert job.mode == "minimize"
        assert trigger.triggered == [job.job_id]

        # Idempotent duplicate schedule returns same job
        job2, created2 = schedule_async_minimization(
            db,
            session_id="ses_min_1",
            profile_id="p_min_1",
            problem_id="max-element-negative",
            original_input=original_in,
            source_code="int main(){return 0;}",
            failure_outcome="wrong_answer",
            controller=ctrl,
            cfg=cfg,
            modal_trigger=trigger,
        )
        assert created2 is False
        assert job2.job_id == job.job_id

        claimed = claim_next_job(db, worker_id="w1", controller=ctrl, cfg=cfg)
        assert claimed is not None and claimed.lease_token

        # Stale fencing token MUST be rejected
        with pytest.raises(PermissionError):
            apply_minimization_result(
                db,
                job_id=claimed.job_id,
                lease_token="stale-wrong-token",
                session_id="ses_min_1",
                original_input=original_in,
                reduced_input="1\n-1\n",
                reduction_succeeded=True,
                reproduced_failure=True,
                reduction_attempts=3,
                minimization_status="completed",
                controller=ctrl,
            )

        # Valid fenced commit updates reduced_input while strictly preserving original_input & verdict
        res = apply_minimization_result(
            db,
            job_id=claimed.job_id,
            lease_token=claimed.lease_token,
            session_id="ses_min_1",
            original_input=original_in,
            reduced_input="1\n-1\n",
            reduction_succeeded=True,
            reproduced_failure=True,
            reduction_attempts=4,
            minimization_status="completed",
            controller=ctrl,
            duration_ms=120,
        )
        assert res["applied"] is True
        assert res["reduction_succeeded"] is True
        assert res["original_input"] == original_in
        assert res["reduced_input"] == "1\n-1\n"
        assert res["verdict_preserved"] == "verified_failure_found"

        sess = db.query(ValidationSession).filter(ValidationSession.session_id == "ses_min_1").first()
        assert sess.verdict == "verified_failure_found"
        assert sess.summary_metrics["minimization_status"] == "completed"


def test_phase4_failed_minimization_never_discards_original_or_flips_verdict():
    SessionFactory = _make_session_factory()
    cfg = Settings(payg_mode=True, execution_provider="modal", worker_shared_secret="sec")
    ctrl = WorkerLifecycleController(cfg=cfg)
    original_in = "3\n-5 -2 -9\n"

    with SessionFactory() as db:
        db.add(Profile(profile_id="p_min_2", display_name="Min Timeout Tester"))
        db.add(
            ValidationSession(
                session_id="ses_min_2",
                problem_id="max-element-negative",
                profile_id="p_min_2",
                mode="programmer",
                workflow_status="completed",
                verdict="verified_failure_found",
                summary_metrics={},
            )
        )
        db.commit()

        job, _ = schedule_async_minimization(
            db,
            session_id="ses_min_2",
            profile_id="p_min_2",
            problem_id="max-element-negative",
            original_input=original_in,
            source_code="int main(){return 0;}",
            failure_outcome="wrong_answer",
            controller=ctrl,
            cfg=cfg,
            modal_trigger=_StubModalTrigger(),
        )
        claimed = claim_next_job(db, worker_id="w2", controller=ctrl, cfg=cfg)
        res = apply_minimization_result(
            db,
            job_id=claimed.job_id,
            lease_token=claimed.lease_token,
            session_id="ses_min_2",
            original_input=original_in,
            reduced_input="1\n-1\n",
            reduction_succeeded=True,
            reproduced_failure=False,  # Unverified reduction MUST be rejected!
            reduction_attempts=5,
            minimization_status="timed_out",
            controller=ctrl,
        )
        assert res["reduction_succeeded"] is False
        assert res["reduced_input"] == original_in
        assert res["verdict_preserved"] == "verified_failure_found"

