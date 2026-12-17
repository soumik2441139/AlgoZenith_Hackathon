"""Durable Database-Backed Asynchronous Validation Job Queue (FCFS, Leased, Fenced, Idempotent)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from backend.app.config.provider_capabilities import (
    requires_consumer_dispatch,
    requires_local_vm,
)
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


def serialize_job(job: AsyncValidationJob, *, include_lease_token: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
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
        "reserved_seconds": job.reserved_seconds,
        "lease_expires_at": job.lease_expires_at.isoformat() if job.lease_expires_at else None,
        "result_summary": job.result_summary,
        "error": job.error,
        "finalization_status": getattr(job, "finalization_status", "pending"),
        "finalization_attempts": getattr(job, "finalization_attempts", 0),
        "finalization_error": getattr(job, "finalization_error", None),
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }
    if include_lease_token:
        data["lease_token"] = job.lease_token
    return data


def enqueue_validation_job(
    db: Session,
    *,
    profile_id: str,
    problem_id: str,
    mode: str,
    payload: dict[str, Any],
    controller: WorkerLifecycleController,
    idempotency_key: str | None = None,
    session_id: str | None = None,
    cfg: Settings | None = None,
    qstash_dispatcher: Any | None = None,
    modal_trigger: Any | None = None,
) -> tuple[AsyncValidationJob, bool]:
    """Durably persist a validation job (and optional QStash transactional outbox row atomically).

    Provider-aware dispatch:
      - `qstash_enabled=True`: writes `JobDispatchOutbox` in the exact same DB transaction and
        publishes opaque `{"job_id"}` via QStash (crash-safe recovery via outbox flush).
      - `execution_provider == "modal"`: VM-independent (does not require an Azure worker VM).
      - `execution_provider == "docker"` (default): triggers single-flight Azure worker VM start.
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

    now = _utcnow()
    # Atomic capacity reservation (fail-closed against daily/monthly ceilings & emergency stop)
    reserved = controller.reserve_admission_capacity(db, reserve_seconds=c.async_job_reserve_seconds, now=now)

    job = AsyncValidationJob(
        job_id=f"job_{uuid.uuid4().hex[:12]}",
        idempotency_key=idempotency_key,
        profile_id=profile_id,
        problem_id=problem_id,
        mode=mode,
        status="queued",
        payload=payload,
        session_id=session_id,
        attempts=0,
        max_attempts=c.async_job_max_attempts,
        deadline_seconds=150,
        reserved_seconds=reserved,
        created_at=now,
        updated_at=now,
    )
    db.add(job)

    outbox_row = None
    if c.qstash_enabled:
        from backend.app.orchestration.qstash_dispatcher import enqueue_outbox_event

        dest = c.qstash_dispatch_url.strip()
        if not dest:
            db.rollback()
            raise VMControlError("QSTASH_ENABLED=true requires QSTASH_DISPATCH_URL.")
        outbox_row = enqueue_outbox_event(db, job_id=job.job_id, destination_url=dest, now=now)

    # Single atomic commit persists BOTH job and outbox row together!
    db.commit()
    db.refresh(job)

    if outbox_row is not None:
        from backend.app.orchestration.qstash_dispatcher import QStashDispatcher

        disp = qstash_dispatcher or QStashDispatcher(
            token=c.qstash_token,
            publish_lease_seconds=c.qstash_publish_lease_seconds,
        )
        disp.publish_row(db, outbox_row, controller=controller)
        db.refresh(job)
        return job, True

    # Capability-driven remote consumer handoff (H1): any provider requiring cloud consumer dispatch
    if requires_consumer_dispatch(getattr(c, "execution_provider", "docker")):
        from backend.app.orchestration.modal_dispatcher import (
            ModalConsumerUnavailableError,
            build_modal_consumer_trigger,
        )

        trigger = modal_trigger or build_modal_consumer_trigger(c)
        try:
            trigger.trigger_consumer(job_id=job.job_id)
        except ModalConsumerUnavailableError as exc:
            # Fail closed: never strand a queued Modal job with no durable consumer
            job.status = "failed"
            job.error = {
                "code": "MODAL_CONSUMER_UNCONFIGURED",
                "message": str(exc),
                "retryable": True,
            }
            job.completed_at = _utcnow()
            job.updated_at = _utcnow()
            if job.reserved_seconds > 0:
                controller.release_reserved_capacity(db, reserved_seconds=job.reserved_seconds, now=_utcnow())
                job.reserved_seconds = 0
            db.commit()
            db.refresh(job)
            raise
        return job, True

    # Default Azure Docker PAYG: trigger idempotent worker VM startup if deallocated
    try:
        decision = controller.ensure_worker_started(db, already_reserved_seconds=reserved)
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
        if job.reserved_seconds > 0:
            controller.release_reserved_capacity(db, reserved_seconds=job.reserved_seconds)
            job.reserved_seconds = 0
        db.commit()
        db.refresh(job)

    return job, True


def recover_expired_leases(
    db: Session,
    *,
    now: datetime | None = None,
    controller: WorkerLifecycleController | None = None,
) -> list[str]:
    """Requeue running jobs whose worker lease expired (or fail them if max_attempts exhausted).

    Clears `lease_token` so stale workers holding the expired fencing token are rejected on late completion.
    """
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
                job.lease_token = None
                job.lease_expires_at = None
                job.error = {
                    "code": "WORKER_LEASE_EXPIRED",
                    "message": f"Worker lease expired on attempt {job.attempts}; requeued.",
                    "retryable": True,
                }
            else:
                job.status = "failed"
                job.worker_id = None
                job.lease_token = None
                job.lease_expires_at = None
                job.completed_at = cur
                job.error = {
                    "code": "WORKER_LEASE_EXHAUSTED",
                    "message": f"Worker crashed/timed out across all {job.max_attempts} attempts.",
                    "retryable": False,
                }
                if controller is not None and job.reserved_seconds > 0:
                    controller.release_reserved_capacity(db, reserved_seconds=job.reserved_seconds, now=cur)
                    job.reserved_seconds = 0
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
    """Atomically claim the oldest queued/starting_worker job (FCFS) with a fresh fencing token."""
    c = cfg or default_settings
    cur = _as_utc(now) or _utcnow()

    # Recover any abandoned leases before claiming
    recover_expired_leases(db, now=cur, controller=controller)

    # Local VM sandbox readiness probe applies ONLY to providers that require a local VM.
    if requires_local_vm(c.execution_provider) and not controller.control_plane.is_sandbox_ready():
        return None

    candidate = (
        db.query(AsyncValidationJob)
        .filter(AsyncValidationJob.status.in_(("queued", "starting_worker")))
        .order_by(AsyncValidationJob.created_at.asc())
        .first()
    )
    if candidate is None:
        return None

    # Atomic optimistic claim with fresh cryptographic fencing token
    lease_until = cur + timedelta(seconds=c.async_job_lease_seconds)
    fencing_token = uuid.uuid4().hex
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
                AsyncValidationJob.lease_token: fencing_token,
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

    controller.record_activity(db, elapsed_seconds=0, now=cur)
    db.commit()
    return db.get(AsyncValidationJob, candidate.job_id)


def heartbeat_job(
    db: Session,
    *,
    job_id: str,
    worker_id: str,
    lease_token: str | None = None,
    cfg: Settings | None = None,
    now: datetime | None = None,
) -> AsyncValidationJob | None:
    """Extend an active worker lease only if worker_id AND fencing lease_token match atomically."""
    c = cfg or default_settings
    cur = _as_utc(now) or _utcnow()
    new_expiry = cur + timedelta(seconds=c.async_job_lease_seconds)

    filters = [
        AsyncValidationJob.job_id == job_id,
        AsyncValidationJob.status == "running",
        AsyncValidationJob.worker_id == worker_id,
    ]
    if lease_token is not None:
        filters.append(AsyncValidationJob.lease_token == lease_token)
    else:
        # Require explicit fencing token whenever the job has one assigned
        existing = db.get(AsyncValidationJob, job_id)
        if existing is None or existing.lease_token is not None:
            return None

    updated = (
        db.query(AsyncValidationJob)
        .filter(*filters)
        .update(
            {
                AsyncValidationJob.lease_expires_at: new_expiry,
                AsyncValidationJob.updated_at: cur,
            },
            synchronize_session=False,
        )
    )
    if updated != 1:
        db.rollback()
        return None
    db.commit()
    return db.get(AsyncValidationJob, job_id)


def complete_job(
    db: Session,
    *,
    job_id: str,
    worker_id: str,
    controller: WorkerLifecycleController,
    lease_token: str | None = None,
    final_status: str = "completed",
    session_id: str | None = None,
    result_summary: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    elapsed_seconds: int = 0,
    now: datetime | None = None,
) -> AsyncValidationJob | None:
    """Atomically finalize a job ONLY if worker_id AND fencing lease_token still hold the lease."""
    if final_status not in {"completed", "partially_completed", "failed"}:
        raise ValueError(f"Invalid terminal job status: {final_status}")
    cur = _as_utc(now) or _utcnow()

    existing = db.get(AsyncValidationJob, job_id)
    if existing is None:
        return None
    if existing.lease_token is not None and lease_token != existing.lease_token:
        return None

    filters = [
        AsyncValidationJob.job_id == job_id,
        AsyncValidationJob.status == "running",
        AsyncValidationJob.worker_id == worker_id,
    ]
    if existing.lease_token is not None:
        filters.append(AsyncValidationJob.lease_token == lease_token)

    reserved_to_release = existing.reserved_seconds
    updated = (
        db.query(AsyncValidationJob)
        .filter(*filters)
        .update(
            {
                AsyncValidationJob.status: final_status,
                AsyncValidationJob.session_id: session_id or existing.session_id,
                AsyncValidationJob.result_summary: result_summary,
                AsyncValidationJob.error: error,
                AsyncValidationJob.lease_token: None,
                AsyncValidationJob.lease_expires_at: None,
                AsyncValidationJob.reserved_seconds: 0,
                AsyncValidationJob.completed_at: cur,
                AsyncValidationJob.updated_at: cur,
            },
            synchronize_session=False,
        )
    )
    if updated != 1:
        db.rollback()
        return None

    if reserved_to_release > 0:
        controller.release_reserved_capacity(db, reserved_seconds=reserved_to_release, now=cur)
    controller.record_activity(db, elapsed_seconds=elapsed_seconds, now=cur)
    db.commit()
    return db.get(AsyncValidationJob, job_id)


def stage_job_completion(
    db: Session,
    *,
    job_id: str,
    worker_id: str,
    lease_token: str | None = None,
    final_status: str = "completed",
    session_id: str | None = None,
    engine_report: dict[str, Any] | None = None,
    result_summary: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    cfg: Settings | None = None,
    now: datetime | None = None,
) -> AsyncValidationJob | None:
    """Phase 1 of H4 durable completion: persist validated raw report and enter `finalizing`
    WITHOUT releasing the lease or marking the job terminal.

    Supports idempotent retry when the same `(worker_id, lease_token)` re-submits after a
    transient finalization crash.
    """
    if final_status not in {"completed", "partially_completed", "failed"}:
        raise ValueError(f"Invalid terminal job status: {final_status}")
    c = cfg or default_settings
    cur = _as_utc(now) or _utcnow()

    existing = db.get(AsyncValidationJob, job_id)
    if existing is None:
        return None
    if existing.lease_token is not None and lease_token != existing.lease_token:
        return None

    filters = [
        AsyncValidationJob.job_id == job_id,
        AsyncValidationJob.status.in_(("running", "finalizing")),
        AsyncValidationJob.worker_id == worker_id,
    ]
    if existing.lease_token is not None:
        filters.append(AsyncValidationJob.lease_token == lease_token)

    extended_lease = cur + timedelta(seconds=max(60, c.async_job_lease_seconds))
    updated = (
        db.query(AsyncValidationJob)
        .filter(*filters)
        .update(
            {
                AsyncValidationJob.status: "finalizing",
                AsyncValidationJob.finalization_status: "finalizing",
                AsyncValidationJob.finalization_attempts: AsyncValidationJob.finalization_attempts + 1,
                AsyncValidationJob.finalization_error: None,
                AsyncValidationJob.session_id: session_id or existing.session_id,
                AsyncValidationJob.raw_engine_report: engine_report if engine_report is not None else existing.raw_engine_report,
                AsyncValidationJob.raw_target_status: final_status,
                AsyncValidationJob.result_summary: result_summary if result_summary is not None else existing.result_summary,
                AsyncValidationJob.error: error if error is not None else existing.error,
                AsyncValidationJob.lease_expires_at: extended_lease,
                AsyncValidationJob.updated_at: cur,
            },
            synchronize_session=False,
        )
    )
    if updated != 1:
        db.rollback()
        return None
    db.commit()
    return db.get(AsyncValidationJob, job_id)


def record_finalization_failure(
    db: Session,
    *,
    job_id: str,
    error_message: str,
    now: datetime | None = None,
) -> AsyncValidationJob | None:
    """Keep job in non-terminal `finalizing` state with recorded error so retry/reconciler repairs it."""
    cur = _as_utc(now) or _utcnow()
    job = db.get(AsyncValidationJob, job_id)
    if job is None or job.status in TERMINAL_JOB_STATES:
        return job
    job.finalization_status = "failed"
    job.finalization_error = str(error_message)[:1000]
    job.updated_at = cur
    db.commit()
    db.refresh(job)
    return job


def commit_job_finalization(
    db: Session,
    *,
    job_id: str,
    controller: WorkerLifecycleController,
    worker_id: str | None = None,
    lease_token: str | None = None,
    elapsed_seconds: int = 0,
    allow_reconciler_override: bool = False,
    now: datetime | None = None,
) -> AsyncValidationJob | None:
    """Phase 2 of H4 durable completion: transition `finalizing` -> terminal status ONLY
    after product finalization (TestResults, Explanation, Hints, Mistake Memory, MutationReport)
    has durably committed.
    """
    cur = _as_utc(now) or _utcnow()
    existing = db.get(AsyncValidationJob, job_id)
    if existing is None:
        return None
    if existing.status in TERMINAL_JOB_STATES and existing.finalization_status == "finalized":
        return existing
    if existing.status != "finalizing":
        return None

    target_status = existing.raw_target_status or "completed"
    if target_status not in {"completed", "partially_completed", "failed"}:
        target_status = "completed"

    filters = [
        AsyncValidationJob.job_id == job_id,
        AsyncValidationJob.status == "finalizing",
    ]
    if not allow_reconciler_override:
        if worker_id is not None:
            filters.append(AsyncValidationJob.worker_id == worker_id)
        if existing.lease_token is not None:
            if lease_token != existing.lease_token:
                return None
            filters.append(AsyncValidationJob.lease_token == lease_token)

    reserved_to_release = existing.reserved_seconds
    updated = (
        db.query(AsyncValidationJob)
        .filter(*filters)
        .update(
            {
                AsyncValidationJob.status: target_status,
                AsyncValidationJob.finalization_status: "finalized",
                AsyncValidationJob.finalization_error: None,
                AsyncValidationJob.lease_token: None,
                AsyncValidationJob.lease_expires_at: None,
                AsyncValidationJob.reserved_seconds: 0,
                AsyncValidationJob.completed_at: cur,
                AsyncValidationJob.updated_at: cur,
            },
            synchronize_session=False,
        )
    )
    if updated != 1:
        db.rollback()
        return None

    if reserved_to_release > 0:
        controller.release_reserved_capacity(db, reserved_seconds=reserved_to_release, now=cur)
    controller.record_activity(db, elapsed_seconds=elapsed_seconds, now=cur)
    db.commit()
    return db.get(AsyncValidationJob, job_id)


def find_stale_finalizing_jobs(
    db: Session,
    *,
    now: datetime | None = None,
    include_failed_finalization: bool = True,
) -> list[AsyncValidationJob]:
    """Find jobs stuck in `finalizing` (either lease expired or previous finalization errored)."""
    cur = _as_utc(now) or _utcnow()
    jobs = (
        db.query(AsyncValidationJob)
        .filter(AsyncValidationJob.status == "finalizing")
        .order_by(AsyncValidationJob.updated_at.asc())
        .all()
    )
    out: list[AsyncValidationJob] = []
    for job in jobs:
        exp = _as_utc(job.lease_expires_at)
        if (include_failed_finalization and job.finalization_status == "failed") or exp is None or exp <= cur:
            out.append(job)
    return out


def cancel_job(
    db: Session,
    *,
    job_id: str,
    profile_id: str,
    controller: WorkerLifecycleController | None = None,
) -> AsyncValidationJob | None:
    job = db.get(AsyncValidationJob, job_id)
    if not job or job.profile_id != profile_id:
        return None
    if job.status not in {"queued", "starting_worker"}:
        return job
    now = _utcnow()
    job.status = "cancelled"
    job.completed_at = now
    job.updated_at = now
    if controller is not None and job.reserved_seconds > 0:
        controller.release_reserved_capacity(db, reserved_seconds=job.reserved_seconds, now=now)
        job.reserved_seconds = 0
    db.commit()
    db.refresh(job)
    return job
