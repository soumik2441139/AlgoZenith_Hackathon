"""Phase 4 — Asynchronous Counterexample Minimization (Durable, Outbox-Backed, Fenced).

Design invariants:
  1. Initial verified failure + original failing testcase + expected/actual outputs are persisted
     and returned IMMEDIATELY without blocking on minimization.
  2. Background minimization reuses the existing PostgreSQL `async_jobs` + `job_dispatch_outbox`
     + QStash + worker lease/fencing infrastructure (no new queue platform).
  3. Original counterexample is NEVER discarded.
  4. A failed, timed-out, or cancelled minimization NEVER flips a verified failure into a pass.
  5. A minimized testcase is persisted ONLY when `reproduced_failure=True` and strictly smaller
     than the original input.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy.orm import Session

from backend.app.config.settings import Settings, settings as default_settings
from backend.app.orchestration.job_queue import enqueue_validation_job
from backend.app.orchestration.worker_controller import WorkerLifecycleController
from database.models import AsyncValidationJob, TestResultRecord, ValidationSession

MinimizationState = Literal["pending", "running", "completed", "failed", "timed_out", "skipped"]
VALID_MINIMIZATION_STATES: frozenset[str] = frozenset(
    {"pending", "running", "completed", "failed", "timed_out", "skipped"}
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def schedule_async_minimization(
    db: Session,
    *,
    session_id: str,
    profile_id: str,
    problem_id: str,
    original_input: str,
    source_code: str,
    failure_outcome: str,
    controller: WorkerLifecycleController,
    cfg: Settings | None = None,
    qstash_dispatcher: Any | None = None,
    modal_trigger: Any | None = None,
) -> tuple[AsyncValidationJob, bool]:
    """Durably mark a session's minimization as `pending` and enqueue an idempotent background job."""
    session = db.query(ValidationSession).filter(ValidationSession.session_id == session_id).first()
    if session is None:
        raise ValueError(f"Validation session '{session_id}' not found.")

    metrics = dict(session.summary_metrics or {})
    metrics["minimization_status"] = "pending"
    metrics["original_counterexample_preserved"] = True
    session.summary_metrics = metrics
    db.flush()

    payload = {
        "session_id": session_id,
        "problem_id": problem_id,
        "source_code": source_code,
        "original_input": original_input,
        "failure_outcome": failure_outcome,
    }
    return enqueue_validation_job(
        db,
        profile_id=profile_id,
        problem_id=problem_id,
        mode="minimize",
        payload=payload,
        controller=controller,
        idempotency_key=f"minimize:{session_id}",
        session_id=session_id,
        cfg=cfg or default_settings,
        qstash_dispatcher=qstash_dispatcher,
        modal_trigger=modal_trigger,
    )


def apply_minimization_result(
    db: Session,
    *,
    job_id: str,
    lease_token: str,
    session_id: str,
    original_input: str,
    reduced_input: str | None,
    reduction_succeeded: bool,
    reproduced_failure: bool,
    reduction_attempts: int,
    minimization_status: MinimizationState,
    controller: WorkerLifecycleController,
    duration_ms: int = 0,
) -> dict[str, Any]:
    """Commit a fenced background minimization result while strictly preserving original evidence & verdict."""
    if minimization_status not in VALID_MINIMIZATION_STATES:
        raise ValueError(f"Invalid minimization_status: {minimization_status!r}")

    job = db.query(AsyncValidationJob).filter(AsyncValidationJob.job_id == job_id).first()
    if job is None:
        raise ValueError(f"Minimization job '{job_id}' not found.")
    if job.status in {"completed", "failed", "cancelled"}:
        # Idempotent replay guard
        return {"applied": False, "reason": "already_terminal", "job_status": job.status}
    if not lease_token or job.lease_token != lease_token:
        raise PermissionError("Stale worker lease_token rejected for background minimization.")

    session = db.query(ValidationSession).filter(ValidationSession.session_id == session_id).first()
    if session is None:
        raise ValueError(f"Validation session '{session_id}' not found.")

    # Never fabricate or accept an unverified minimization.
    accepted_reduction = (
        bool(reduction_succeeded)
        and bool(reproduced_failure)
        and isinstance(reduced_input, str)
        and len(reduced_input) > 0
        and len(reduced_input) < len(original_input)
    )
    final_reduced = reduced_input if accepted_reduction else original_input

    # Update matching failing TestResultRecord while strictly preserving original_input.
    failing_rows = (
        db.query(TestResultRecord)
        .filter(TestResultRecord.session_id == session_id)
        .all()
    )
    updated_records = 0
    for rec in failing_rows:
        ce = dict(rec.counterexample or {}) if isinstance(rec.counterexample, dict) else {}
        if ce.get("original_input") == original_input or rec.input_data == original_input:
            ce["original_input"] = original_input
            ce["reduced_input"] = final_reduced
            ce["reduction_succeeded"] = accepted_reduction
            ce["original_complexity"] = len(original_input)
            ce["reduced_complexity"] = len(final_reduced)
            ce["reduction_attempts"] = int(reduction_attempts)
            ce["budget_exhausted"] = minimization_status == "timed_out"
            ce["minimization_status"] = minimization_status
            rec.counterexample = ce
            updated_records += 1

    # Preserve authoritative session verdict — NEVER flip a verified failure into a pass.
    metrics = dict(session.summary_metrics or {})
    metrics["minimization_status"] = minimization_status
    metrics["minimization_duration_ms"] = int(duration_ms)
    metrics["minimization_attempts"] = int(reduction_attempts)
    metrics["reduction_succeeded"] = accepted_reduction
    metrics["original_counterexample_preserved"] = True
    session.summary_metrics = metrics

    now = _utcnow()
    job.status = "completed" if minimization_status in {"completed", "skipped"} else "failed"
    job.completed_at = now
    job.updated_at = now
    job.lease_expires_at = None
    job.result_summary = {
        "session_id": session_id,
        "minimization_status": minimization_status,
        "reduction_succeeded": accepted_reduction,
        "original_complexity": len(original_input),
        "reduced_complexity": len(final_reduced),
        "reduction_attempts": int(reduction_attempts),
        "updated_records": updated_records,
    }
    if job.reserved_seconds > 0:
        controller.release_admission_capacity(db, release_seconds=job.reserved_seconds, now=now)
        job.reserved_seconds = 0

    db.commit()
    return {
        "applied": True,
        "session_id": session_id,
        "verdict_preserved": session.verdict,
        "minimization_status": minimization_status,
        "reduction_succeeded": accepted_reduction,
        "original_input": original_input,
        "reduced_input": final_reduced,
        "updated_records": updated_records,
    }
