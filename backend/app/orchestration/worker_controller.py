"""On-Demand Azure Validation Worker Lifecycle Controller & Compute-Budget Safeguards.

Responsibilities:
  - Idempotent VM startup with single-flight coordination (no duplicate starts under concurrent requests).
  - Actual Azure power-state verification and fail-closed budget admission.
  - Persistent daily and monthly runtime accounting in `worker_runtime_ledger`.
  - Safe idle deallocation (refuses shutdown while jobs are queued, leased, or running).
  - Independent verification that the VM reaches `deallocated` state + emergency operator stop.

IMPORTANT: Runtime accounting is a conservative application-side safeguard, NOT an absolute
Azure invoice guarantee. Actual Azure invoices include rounding, disk storage, networking, and taxes.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from sqlalchemy.orm import Session

from backend.app.config.settings import Settings, settings as default_settings
from database.models import AsyncValidationJob, WorkerRuntimeLedger

ACTIVE_JOB_STATES = ("queued", "starting_worker", "running")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class VMControlError(RuntimeError):
    """Raised when the Azure VM control plane fails to start, stop, or inspect the worker."""


class BudgetExhaustedError(RuntimeError):
    """Raised when conservative daily/monthly worker runtime budget or emergency stop blocks admission."""


class VMControlPlane(Protocol):
    """Pluggable Azure VM control plane (real Managed Identity REST client or test double)."""

    def get_power_state(self) -> str:
        """Return normalized power state: running | starting | deallocating | deallocated | unknown."""

    def start_vm(self) -> None:
        """Initiate VM startup."""

    def deallocate_vm(self) -> None:
        """Initiate VM deallocation (stops compute billing)."""

    def is_sandbox_ready(self) -> bool:
        """Return whether the worker's Docker C++17 sandbox reports ready."""


class NoopVMControlPlane:
    """Default local/dev control plane when no Azure VM is attached."""

    def get_power_state(self) -> str:
        return "running"

    def start_vm(self) -> None:
        return None

    def deallocate_vm(self) -> None:
        return None

    def is_sandbox_ready(self) -> bool:
        return True


@dataclass(frozen=True)
class LifecycleDecision:
    action: str  # noop | started | deallocated | blocked_active_jobs | blocked_budget | failed
    vm_state: str
    detail: str


class WorkerLifecycleController:
    """Coordinates on-demand validation VM startup, runtime accounting, and idle deallocation."""

    def __init__(
        self,
        control_plane: VMControlPlane | None = None,
        cfg: Settings | None = None,
        pool_id: str = "default",
    ) -> None:
        self.control_plane: VMControlPlane = control_plane or NoopVMControlPlane()
        self.cfg = cfg or default_settings
        self.pool_id = pool_id
        self._lock = threading.Lock()

    def _get_or_create_ledger(self, db: Session, now: datetime) -> WorkerRuntimeLedger:
        day_utc = now.strftime("%Y-%m-%d")
        month_utc = now.strftime("%Y-%m")
        row = db.get(WorkerRuntimeLedger, self.pool_id)
        if row is None:
            row = WorkerRuntimeLedger(
                pool_id=self.pool_id,
                day_utc=day_utc,
                month_utc=month_utc,
                daily_runtime_seconds=0,
                monthly_runtime_seconds=0,
                vm_state="deallocated",
                emergency_stop=False,
                updated_at=now,
            )
            db.add(row)
            db.flush()
            return row
        if row.day_utc != day_utc:
            row.day_utc = day_utc
            row.daily_runtime_seconds = 0
        if row.month_utc != month_utc:
            row.month_utc = month_utc
            row.monthly_runtime_seconds = 0
        return row

    def check_admission_budget(self, db: Session, *, reserve_seconds: int = 180) -> None:
        """Fail-closed pre-admission check against daily/monthly runtime ceilings & emergency stop."""
        now = _utcnow()
        ledger = self._get_or_create_ledger(db, now)
        if ledger.emergency_stop:
            raise BudgetExhaustedError("Worker emergency stop is active; new validation jobs are paused.")
        if ledger.daily_runtime_seconds + reserve_seconds > self.cfg.worker_max_daily_runtime_seconds:
            raise BudgetExhaustedError(
                f"Daily worker runtime budget exhausted ({ledger.daily_runtime_seconds}s / "
                f"{self.cfg.worker_max_daily_runtime_seconds}s)."
            )
        if ledger.monthly_runtime_seconds + reserve_seconds > self.cfg.worker_max_monthly_runtime_seconds:
            raise BudgetExhaustedError(
                f"Monthly worker runtime budget exhausted ({ledger.monthly_runtime_seconds}s / "
                f"{self.cfg.worker_max_monthly_runtime_seconds}s)."
            )

    def ensure_worker_started(self, db: Session) -> LifecycleDecision:
        """Idempotently start the validation VM if deallocated; single-flight protected."""
        with self._lock:
            now = _utcnow()
            ledger = self._get_or_create_ledger(db, now)
            self.check_admission_budget(db)

            # Query actual Azure power state first to avoid stale DB assumptions
            try:
                actual_state = self.control_plane.get_power_state()
            except Exception as exc:
                ledger.last_error = f"Power-state check failed: {exc}"
                ledger.updated_at = now
                db.commit()
                raise VMControlError(ledger.last_error) from exc

            if actual_state in {"running", "starting"}:
                ledger.vm_state = actual_state
                ledger.last_activity_at = now
                ledger.updated_at = now
                db.commit()
                return LifecycleDecision(
                    action="noop",
                    vm_state=actual_state,
                    detail=f"Worker already {actual_state}; reused without duplicate startup.",
                )

            try:
                self.control_plane.start_vm()
            except Exception as exc:
                ledger.vm_state = actual_state
                ledger.last_error = f"VM start failed: {exc}"
                ledger.updated_at = now
                db.commit()
                raise VMControlError(ledger.last_error) from exc

            ledger.vm_state = "starting"
            ledger.active_boot_id = uuid.uuid4().hex[:12]
            ledger.last_started_at = now
            ledger.last_activity_at = now
            ledger.last_error = None
            ledger.updated_at = now
            db.commit()
            return LifecycleDecision(
                action="started",
                vm_state="starting",
                detail=f"Initiated worker VM startup (boot_id={ledger.active_boot_id}).",
            )

    def record_activity(self, db: Session, *, elapsed_seconds: int = 0) -> WorkerRuntimeLedger:
        """Record job execution activity and accrue billable runtime conservatively."""
        now = _utcnow()
        ledger = self._get_or_create_ledger(db, now)
        if elapsed_seconds > 0:
            ledger.daily_runtime_seconds += int(elapsed_seconds)
            ledger.monthly_runtime_seconds += int(elapsed_seconds)
        ledger.vm_state = "running"
        ledger.last_activity_at = now
        ledger.updated_at = now
        db.flush()
        return ledger

    def set_emergency_stop(self, db: Session, enabled: bool) -> LifecycleDecision:
        """Operator emergency kill-switch: blocks new admissions and deallocates if no running jobs."""
        with self._lock:
            now = _utcnow()
            ledger = self._get_or_create_ledger(db, now)
            ledger.emergency_stop = enabled
            ledger.updated_at = now
            db.commit()
            if enabled:
                return self.evaluate_idle_shutdown(db, force_if_no_running=True)
            return LifecycleDecision(action="noop", vm_state=ledger.vm_state, detail="Emergency stop cleared.")

    def evaluate_idle_shutdown(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        force_if_no_running: bool = False,
    ) -> LifecycleDecision:
        """Deallocate VM only when idle window expired (or max runtime exceeded) AND zero active jobs exist."""
        with self._lock:
            cur = _as_utc(now) or _utcnow()
            ledger = self._get_or_create_ledger(db, cur)

            active_count = (
                db.query(AsyncValidationJob)
                .filter(AsyncValidationJob.status.in_(ACTIVE_JOB_STATES))
                .count()
            )
            if active_count > 0:
                return LifecycleDecision(
                    action="blocked_active_jobs",
                    vm_state=ledger.vm_state,
                    detail=f"Shutdown blocked: {active_count} job(s) still queued/starting/running.",
                )

            actual_state = self.control_plane.get_power_state()
            if actual_state == "deallocated":
                ledger.vm_state = "deallocated"
                ledger.updated_at = cur
                db.commit()
                return LifecycleDecision(action="noop", vm_state="deallocated", detail="Worker already deallocated.")

            last_act = _as_utc(ledger.last_activity_at) or _as_utc(ledger.last_started_at) or cur
            idle_elapsed = (cur - last_act).total_seconds()
            started_at = _as_utc(ledger.last_started_at) or cur
            continuous_elapsed = (cur - started_at).total_seconds()

            should_stop = (
                force_if_no_running
                or idle_elapsed >= self.cfg.worker_idle_shutdown_seconds
                or continuous_elapsed >= self.cfg.worker_max_continuous_runtime_seconds
            )
            if not should_stop:
                return LifecycleDecision(
                    action="noop",
                    vm_state=actual_state,
                    detail=f"Worker warm ({int(idle_elapsed)}s / {self.cfg.worker_idle_shutdown_seconds}s idle).",
                )

            try:
                self.control_plane.deallocate_vm()
                verified_state = self.control_plane.get_power_state()
            except Exception as exc:
                ledger.last_error = f"VM deallocation failed: {exc}"
                ledger.updated_at = cur
                db.commit()
                return LifecycleDecision(
                    action="failed",
                    vm_state=actual_state,
                    detail=ledger.last_error,
                )

            if verified_state != "deallocated":
                ledger.vm_state = verified_state
                ledger.last_error = f"Deallocation requested but power state reported '{verified_state}'."
                ledger.updated_at = cur
                db.commit()
                return LifecycleDecision(
                    action="failed",
                    vm_state=verified_state,
                    detail=ledger.last_error,
                )

            # Accrue final warm-window runtime conservatively (boot + active + idle window)
            session_seconds = max(0, int(continuous_elapsed))
            ledger.daily_runtime_seconds = max(ledger.daily_runtime_seconds, session_seconds)
            ledger.monthly_runtime_seconds += max(0, int(idle_elapsed))
            ledger.vm_state = "deallocated"
            ledger.active_boot_id = None
            ledger.last_error = None
            ledger.updated_at = cur
            db.commit()
            return LifecycleDecision(
                action="deallocated",
                vm_state="deallocated",
                detail="Worker verified deallocated after empty queue idle timeout.",
            )
