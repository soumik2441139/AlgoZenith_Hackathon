"""Durable Database-Backed Asynchronous Validation Job Queue (FCFS, Leased, Idempotent)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from backend.app.config.settings import Settings, settings as default_settings
from backend.app.orchestration.worker_controller import (
    ACTIVE_JOB_STATES,
    BudgetExhaustedError,
    VMControlError,
    WorkerLifecycleController,
)
from database.models import AsyncValidationJob

TERMINAL_JOB_STATES = {"completed", "partially_completed", "failed", "cancelled"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class QueueBackpressureError(RuntimeError):
    """Raised when pending queue depth exceeds configured backpressure ceiling."""


def serialize_job(job: AsyncValidationJob) -> dict[str, Any]:
    return {
        "job_id": job.job_id,
        "idempotency_key": job.idempotency_key,
        "profile_id": job.profile_id,
        "problem_id": job.problem_id,
        "mode": job.mode,
        "status": job.status,
        "session_id": job.session_id,
        "worker_id": job.worker_id,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "deadline_seconds": job.deadline_seconds,
        "lease_expires_at": job.lease_expires_at.isoformat() if job.lease_expires_at else None,
        "result_summary": job.result_summary,
        "error": job.error,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


def enqueue_validation_job(
    db: Session,
    *,
    profile_id: str,
    problem_id: str,
    mode: str,
    payload: dict[str, Any],
    controller: WorkerLifecycleController,
    idempotency_key: str | None = None,
    cfg: Settings | None = None,
) -> tuple[AsyncValidationJob, bool]:
    """Durably persist a validation job before acknowledging; idempotent on (profile_id, idempotency_key).

    Returns (job, created_new).
    """
    c = cfg or default_settings
    if idempotency_key:
        existing = (
            db.query(AsyncValidationJob)
            .filter(
                AsyncValidationJob.profile_id == profile_id,
                AsyncValidationJob.idempotency_key == idempotency_key,
            )
            .first()
        )
        if existing is not None:
            return existing, False

    # Backpressure check
    active_depth = (
        db.query(AsyncValidationJob)
        .filter(AsyncValidationJob.status.in_(ACTIVE_JOB_STATES))
        .count()
    )
    if active_depth >= c.async_queue_max_depth:
        raise QueueBackpressureError(
            f"Validation queue is at capacity ({active_depth}/{c.async_queue_max_depth}). Please retry shortly."
        )

    # Pre-admission worker budget check (fail-closed)
    controller.check_admission_budget(db)

    now = _utcnow()
    job = AsyncValidationJob(
        job_id=f"job_{uuid.uuid4().hex[:12]}",
        idempotency_key=idempotency_key,
        profile_id=profile_id,
        problem_id=problem_id,
        mode=mode,
        status="queued",
        payload=payload,
        attempts=0,
        max_attempts=c.async_job_max_attempts,
        deadline_seconds=150,
        created_at=now,
        updated_at=now,
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    # Trigger idempotent worker VM startup if deallocated
    try:
        decision = controller.ensure_worker_started(db)
        if decision.action == "started" and job.status == "queued":
            job.status = "starting_worker"
            job.updated_at = _utcnow()
            db.commit()
            db.refresh(job)
    except (VMControlError, BudgetExhaustedError) as exc:
        job.status = "failed"
        job.error = {"code": "WORKER_STARTUP_FAILED", "message": str(exc), "retryable": True}
        job.completed_at = _utcnow()
        job.updated_at = _utcnow()
        db.commit()
        db.refresh(job)

    return job, True


def recover_expired_leases(db: Session, *, now: datetime | None = None) -> list[str]:
    """Requeue running jobs whose worker lease expired (or fail them if max_attempts exhausted)."""
    cur = _as_utc(now) or _utcnow()
    running_jobs = (
        db.query(AsyncValidationJob)
        .filter(AsyncValidationJob.status == "running")
        .all()
    )
    recovered: list[str] = []
    for job in running_jobs:
        lease_exp = _as_utc(job.lease_expires_at)
        if lease_exp is not None and lease_exp <= cur:
            if job.attempts < job.max_attempts:
                job.status = "queued"
                job.worker_id = None
                job.lease_expires_at = None
                job.error = {
                    "code": "WORKER_LEASE_EXPIRED",
                    "message": f"Worker lease expired on attempt {job.attempts}; requeued.",
                    "retryable": True,
                }
            else:
                job.status = "failed"
                job.worker_id = None
                job.lease_expires_at = None
                job.completed_at = cur
                job.error = {
                    "code": "WORKER_LEASE_EXHAUSTED",
                    "message": f"Worker crashed/timed out across all {job.max_attempts} attempts.",
                    "retryable": False,
                }
            job.updated_at = cur
            recovered.append(job.job_id)
    if recovered:
        db.commit()
    return recovered


def claim_next_job(
    db: Session,
    *,
    worker_id: str,
    controller: WorkerLifecycleController,
    cfg: Settings | None = None,
    now: datetime | None = None,
) -> AsyncValidationJob | None:
    """Atomically claim the oldest queued/starting_worker job (FCFS) after verifying sandbox readiness."""
    c = cfg or default_settings
    cur = _as_utc(now) or _utcnow()

    # Recover any abandoned leases before claiming
    recover_expired_leases(db, now=cur)

    # Never dispatch jobs before actual sandbox readiness is confirmed
    if not controller.control_plane.is_sandbox_ready():
        return None

    candidate = (
        db.query(AsyncValidationJob)
        .filter(AsyncValidationJob.status.in_(("queued", "starting_worker")))
        .order_by(AsyncValidationJob.created_at.asc())
        .first()
    )
    if candidate is None:
        return None

    # Atomic optimistic claim (prevents duplicate execution across concurrent worker polls)
    lease_until = cur + timedelta(seconds=c.async_job_lease_seconds)
    updated = (
        db.query(AsyncValidationJob)
        .filter(
            AsyncValidationJob.job_id == candidate.job_id,
            AsyncValidationJob.status.in_(("queued", "starting_worker")),
        )
        .update(
            {
                AsyncValidationJob.status: "running",
                AsyncValidationJob.worker_id: worker_id,
                AsyncValidationJob.lease_expires_at: lease_until,
                AsyncValidationJob.attempts: AsyncValidationJob.attempts + 1,
                AsyncValidationJob.started_at: candidate.started_at or cur,
                AsyncValidationJob.updated_at: cur,
            },
            synchronize_session=False,
        )
    )
    if updated != 1:
        db.rollback()
        return None

    controller.record_activity(db, elapsed_seconds=0)
    db.commit()
    return db.get(AsyncValidationJob, candidate.job_id)


def heartbeat_job(
    db: Session,
    *,
    job_id: str,
    worker_id: str,
    cfg: Settings | None = None,
) -> AsyncValidationJob | None:
    c = cfg or default_settings
    now = _utcnow()
    job = db.get(AsyncValidationJob, job_id)
    if not job or job.status != "running" or job.worker_id != worker_id:
        return None
    job.lease_expires_at = now + timedelta(seconds=c.async_job_lease_seconds)
    job.updated_at = now
    db.commit()
    db.refresh(job)
    return job


def complete_job(
    db: Session,
    *,
    job_id: str,
    worker_id: str,
    controller: WorkerLifecycleController,
    final_status: str = "completed",
    session_id: str | None = None,
    result_summary: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    elapsed_seconds: int = 0,
) -> AsyncValidationJob | None:
    if final_status not in {"completed", "partially_completed", "failed"}:
        raise ValueError(f"Invalid terminal job status: {final_status}")
    now = _utcnow()
    job = db.get(AsyncValidationJob, job_id)
    if not job or job.status != "running" or job.worker_id != worker_id:
        return None
    job.status = final_status
    job.session_id = session_id or job.session_id
    job.result_summary = result_summary
    job.error = error
    job.lease_expires_at = None
    job.completed_at = now
    job.updated_at = now
    controller.record_activity(db, elapsed_seconds=elapsed_seconds)
    db.commit()
    db.refresh(job)
    return job


def cancel_job(db: Session, *, job_id: str, profile_id: str) -> AsyncValidationJob | None:
    job = db.get(AsyncValidationJob, job_id)
    if not job or job.profile_id != profile_id:
        return None
    if job.status not in {"queued", "starting_worker"}:
        return job
    now = _utcnow()
    job.status = "cancelled"
    job.completed_at = now
    job.updated_at = now
    db.commit()
    db.refresh(job)
    return job
