"""On-Demand Azure Validation Worker Lifecycle Controller, ARM Adapter & Compute-Budget Safeguards.

Responsibilities:
  - Real Azure ARM VM control-plane adapter using Managed Identity (ACA IDENTITY_ENDPOINT or IMDS).
  - Fail-closed production PAYG factory: never silently uses NoopVMControlPlane when PAYG_MODE=true.
  - Database-level coordination across independent controller instances (no nested-lock deadlocks,
    no startup/shutdown race conditions).
  - Exact wall-clock runtime accounting across boot, execution, idle, failed startup, failed
    deallocation, multiple sessions, and UTC daily/monthly boundaries.
  - Atomic capacity reservation before admitting jobs + release on terminal state.
  - Event-driven reconciliation (`reconcile`) effective even during backend scale-to-zero.

IMPORTANT: Runtime accounting is a conservative application-side safeguard, NOT an absolute
Azure invoice guarantee. Actual Azure invoices include rounding, disk storage, networking, and taxes.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

import httpx
from sqlalchemy.orm import Session

from backend.app.config.provider_capabilities import is_remote_execution_provider
from backend.app.config.settings import Settings, settings as default_settings
from database.models import AsyncValidationJob, WorkerRuntimeLedger

ACTIVE_JOB_STATES = ("queued", "starting_worker", "running", "finalizing")
ARM_API_VERSION = "2024-03-01"
ARM_RESOURCE = "https://management.azure.com/"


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
    """Local/dev-only control plane when PAYG_MODE is disabled."""

    def get_power_state(self) -> str:
        return "running"

    def start_vm(self) -> None:
        return None

    def deallocate_vm(self) -> None:
        return None

    def is_sandbox_ready(self) -> bool:
        return True


class FailClosedVMControlPlane:
    """Fail-closed control plane returned when PAYG_MODE=true is misconfigured."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def get_power_state(self) -> str:
        raise VMControlError(self.reason)

    def start_vm(self) -> None:
        raise VMControlError(self.reason)

    def deallocate_vm(self) -> None:
        raise VMControlError(self.reason)

    def is_sandbox_ready(self) -> bool:
        return False


class AzureARMVMControlPlane:
    """Real Azure Resource Manager Compute REST adapter using Managed Identity (least-privilege).

    Supports:
      - Azure Container Apps Managed Identity (`IDENTITY_ENDPOINT` + `IDENTITY_HEADER`)
      - Azure VM IMDS (`http://169.254.169.254/metadata/identity/oauth2/token`)
    Requires ONLY VM-scoped permissions on the target worker VM:
      - Microsoft.Compute/virtualMachines/read
      - Microsoft.Compute/virtualMachines/instanceView/read
      - Microsoft.Compute/virtualMachines/start/action
      - Microsoft.Compute/virtualMachines/deallocate/action
    """

    def __init__(
        self,
        *,
        subscription_id: str,
        resource_group: str,
        vm_name: str,
        client_id: str | None = None,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        if not subscription_id or not resource_group or not vm_name:
            raise ValueError("subscription_id, resource_group, and vm_name are required for AzureARMVMControlPlane.")
        self.subscription_id = subscription_id.strip()
        self.resource_group = resource_group.strip()
        self.vm_name = vm_name.strip()
        self.client_id = (client_id or "").strip() or None
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds
        self._token: str | None = None
        self._token_expires_at: float = 0.0
        self._token_lock = threading.Lock()

    @property
    def _vm_base_url(self) -> str:
        return (
            f"https://management.azure.com/subscriptions/{self.subscription_id}"
            f"/resourceGroups/{self.resource_group}/providers/Microsoft.Compute"
            f"/virtualMachines/{self.vm_name}"
        )

    def _request(self, method: str, url: str, *, headers: dict[str, str], params: dict[str, str] | None = None) -> httpx.Response:
        if self._http_client is not None:
            return self._http_client.request(method, url, headers=headers, params=params, timeout=self.timeout_seconds)
        with httpx.Client(timeout=self.timeout_seconds) as client:
            return client.request(method, url, headers=headers, params=params)

    def _acquire_token(self) -> str:
        with self._token_lock:
            now_mono = time.monotonic()
            if self._token and now_mono < self._token_expires_at - 60:
                return self._token

            identity_endpoint = os.getenv("IDENTITY_ENDPOINT", "").strip()
            identity_header = os.getenv("IDENTITY_HEADER", "").strip()

            if identity_endpoint and identity_header:
                url = identity_endpoint
                headers = {"X-IDENTITY-HEADER": identity_header}
                params: dict[str, str] = {"resource": ARM_RESOURCE, "api-version": "2019-08-01"}
                if self.client_id:
                    params["client_id"] = self.client_id
            else:
                url = "http://169.254.169.254/metadata/identity/oauth2/token"
                headers = {"Metadata": "true"}
                params = {"resource": ARM_RESOURCE, "api-version": "2018-02-01"}
                if self.client_id:
                    params["client_id"] = self.client_id

            try:
                resp = self._request("GET", url, headers=headers, params=params)
                resp.raise_for_status()
                data = resp.json()
            except Exception as exc:
                raise VMControlError(f"Managed Identity token acquisition failed: {exc}") from exc

            token = str(data.get("access_token") or "").strip()
            if not token:
                raise VMControlError("Managed Identity endpoint returned an empty access_token.")
            expires_in = int(data.get("expires_in") or 300)
            self._token = token
            self._token_expires_at = now_mono + max(60, expires_in)
            return token

    def _arm_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._acquire_token()}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _parse_power_state(instance_view: dict) -> str:
        statuses = instance_view.get("statuses") or []
        for item in statuses:
            code = str(item.get("code") or "").lower()
            if code.startswith("powerstate/"):
                raw = code.split("/", 1)[1]
                if raw in {"running", "starting", "deallocating", "deallocated"}:
                    return raw
                if raw == "stopped":
                    # Stopped (not deallocated) STILL incurs Azure compute charges!
                    return "running"
                return raw
        return "unknown"

    def get_power_state(self) -> str:
        try:
            resp = self._request(
                "GET",
                f"{self._vm_base_url}/instanceView",
                headers=self._arm_headers(),
                params={"api-version": ARM_API_VERSION},
            )
            resp.raise_for_status()
            return self._parse_power_state(resp.json())
        except VMControlError:
            raise
        except Exception as exc:
            raise VMControlError(f"ARM instanceView failed for {self.vm_name}: {exc}") from exc

    def start_vm(self) -> None:
        try:
            resp = self._request(
                "POST",
                f"{self._vm_base_url}/start",
                headers=self._arm_headers(),
                params={"api-version": ARM_API_VERSION},
            )
            if resp.status_code not in {200, 202}:
                resp.raise_for_status()
        except VMControlError:
            raise
        except Exception as exc:
            raise VMControlError(f"ARM start failed for {self.vm_name}: {exc}") from exc

    def deallocate_vm(self) -> None:
        try:
            resp = self._request(
                "POST",
                f"{self._vm_base_url}/deallocate",
                headers=self._arm_headers(),
                params={"api-version": ARM_API_VERSION},
            )
            if resp.status_code not in {200, 202}:
                resp.raise_for_status()
        except VMControlError:
            raise
        except Exception as exc:
            raise VMControlError(f"ARM deallocate failed for {self.vm_name}: {exc}") from exc

    def is_sandbox_ready(self) -> bool:
        # Pull worker verifies local 127.0.0.1:8002/health sandbox_ready=true before claiming.
        return True


def build_control_plane(cfg: Settings | None = None) -> VMControlPlane:
    """Build the appropriate VM control plane; FAIL CLOSED when PAYG_MODE=true is misconfigured."""
    c = cfg or default_settings
    if not c.payg_mode:
        return NoopVMControlPlane()

    missing = []
    if not c.azure_subscription_id.strip():
        missing.append("AZURE_SUBSCRIPTION_ID")
    if not c.azure_resource_group.strip():
        missing.append("AZURE_RESOURCE_GROUP")
    if not c.azure_worker_vm_name.strip():
        missing.append("AZURE_WORKER_VM_NAME")
    if not c.worker_shared_secret.strip():
        missing.append("WORKER_SHARED_SECRET")

    if missing:
        return FailClosedVMControlPlane(
            f"PAYG_MODE=true fail-closed: missing required Azure worker settings: {', '.join(missing)}"
        )

    return AzureARMVMControlPlane(
        subscription_id=c.azure_subscription_id,
        resource_group=c.azure_resource_group,
        vm_name=c.azure_worker_vm_name,
        client_id=c.azure_managed_identity_client_id or None,
    )


@dataclass(frozen=True)
class LifecycleDecision:
    action: str  # noop | started | deallocated | blocked_active_jobs | blocked_budget | failed
    vm_state: str
    detail: str


def _accrue_interval_across_boundaries(
    ledger: WorkerRuntimeLedger,
    start_dt: datetime,
    end_dt: datetime,
) -> int:
    """Accrue wall-clock billable seconds across UTC midnight and month-end boundaries.

    Returns total elapsed seconds accounted between start_dt and end_dt.
    """
    s = _as_utc(start_dt)
    e = _as_utc(end_dt)
    if s is None or e is None or e <= s:
        return 0

    total_accrued = 0
    cursor = s
    while cursor < e:
        day_str = cursor.strftime("%Y-%m-%d")
        month_str = cursor.strftime("%Y-%m")
        if ledger.day_utc != day_str:
            ledger.day_utc = day_str
            ledger.daily_runtime_seconds = 0
        if ledger.month_utc != month_str:
            ledger.month_utc = month_str
            ledger.monthly_runtime_seconds = 0

        next_midnight = (cursor.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))
        segment_end = min(e, next_midnight)
        seg_seconds = int((segment_end - cursor).total_seconds())
        if seg_seconds > 0:
            ledger.daily_runtime_seconds += seg_seconds
            ledger.monthly_runtime_seconds += seg_seconds
            total_accrued += seg_seconds
        cursor = segment_end

    # Ensure ledger reflects end_dt's UTC day/month if end_dt landed exactly on midnight
    end_day = e.strftime("%Y-%m-%d")
    end_month = e.strftime("%Y-%m")
    if ledger.day_utc != end_day:
        ledger.day_utc = end_day
        ledger.daily_runtime_seconds = 0
    if ledger.month_utc != end_month:
        ledger.month_utc = end_month
        ledger.monthly_runtime_seconds = 0

    return total_accrued


class WorkerLifecycleController:
    """Coordinates on-demand validation VM startup, runtime accounting, and idle deallocation.

    Uses database-level row locking (`SELECT ... FOR UPDATE` on PostgreSQL; transactional lock on SQLite)
    plus an RLock in-process so multiple independent controller instances cannot race on startup/shutdown
    and `set_emergency_stop` never deadlocks.
    """

    def __init__(
        self,
        control_plane: VMControlPlane | None = None,
        cfg: Settings | None = None,
        pool_id: str = "default",
    ) -> None:
        self.cfg = cfg or default_settings
        self.control_plane: VMControlPlane = control_plane if control_plane is not None else build_control_plane(self.cfg)
        self.pool_id = pool_id
        self._lock = threading.RLock()

    @property
    def _is_remote_provider(self) -> bool:
        return is_remote_execution_provider(getattr(self.cfg, "execution_provider", "docker"))

    @property
    def _modal_provider(self) -> bool:
        """Backward-compatible alias for `_is_remote_provider` (capability-driven)."""
        return self._is_remote_provider

    def _lock_ledger_row(self, db: Session, now: datetime) -> WorkerRuntimeLedger:
        """Fetch (or create) the pool ledger row with DB-level row lock when supported."""
        cur = _as_utc(now) or _utcnow()
        day_utc = cur.strftime("%Y-%m-%d")
        month_utc = cur.strftime("%Y-%m")

        dialect = db.bind.dialect.name if db.bind is not None else ""
        query = db.query(WorkerRuntimeLedger).filter(WorkerRuntimeLedger.pool_id == self.pool_id)
        if dialect in {"postgresql", "mysql", "oracle", "mssql"}:
            query = query.with_for_update()

        row = query.first()
        if row is None:
            row = WorkerRuntimeLedger(
                pool_id=self.pool_id,
                day_utc=day_utc,
                month_utc=month_utc,
                daily_runtime_seconds=0,
                monthly_runtime_seconds=0,
                reserved_runtime_seconds=0,
                vm_state="deallocated",
                emergency_stop=False,
                updated_at=cur,
            )
            db.add(row)
            db.flush()
            return row

        if self._modal_provider:
            # Older Modal claims stored VM state and a billing cursor here. A Modal
            # Sandbox has no continuously allocated VM to bill between jobs.
            # Preserve measured counters and admission reservations during repair.
            row.vm_state = "deallocated"
            row.active_boot_id = None
            row.last_billed_at = None

        # Roll over counters cleanly if day/month advanced while deallocated
        if row.last_billed_at is None:
            if row.day_utc != day_utc:
                row.day_utc = day_utc
                row.daily_runtime_seconds = 0
            if row.month_utc != month_utc:
                row.month_utc = month_utc
                row.monthly_runtime_seconds = 0
        return row

    def _accrue_running_time(self, ledger: WorkerRuntimeLedger, now: datetime) -> int:
        """Accrue billable wall-clock seconds from `last_billed_at` up to `now`."""
        if self._modal_provider:
            return 0
        cur = _as_utc(now) or _utcnow()
        if ledger.last_billed_at is None:
            return 0
        accrued = _accrue_interval_across_boundaries(ledger, ledger.last_billed_at, cur)
        ledger.last_billed_at = cur
        return accrued

    def _assert_budget_available(self, ledger: WorkerRuntimeLedger, *, reserve_seconds: int) -> None:
        if ledger.emergency_stop:
            raise BudgetExhaustedError("Worker emergency stop is active; new validation jobs are paused.")
        projected_daily = ledger.daily_runtime_seconds + ledger.reserved_runtime_seconds + reserve_seconds
        if projected_daily > self.cfg.worker_max_daily_runtime_seconds:
            raise BudgetExhaustedError(
                f"Daily worker runtime budget exhausted ({ledger.daily_runtime_seconds}s used + "
                f"{ledger.reserved_runtime_seconds}s reserved + {reserve_seconds}s requested > "
                f"{self.cfg.worker_max_daily_runtime_seconds}s)."
            )
        projected_monthly = ledger.monthly_runtime_seconds + ledger.reserved_runtime_seconds + reserve_seconds
        if projected_monthly > self.cfg.worker_max_monthly_runtime_seconds:
            raise BudgetExhaustedError(
                f"Monthly worker runtime budget exhausted ({ledger.monthly_runtime_seconds}s used + "
                f"{ledger.reserved_runtime_seconds}s reserved + {reserve_seconds}s requested > "
                f"{self.cfg.worker_max_monthly_runtime_seconds}s)."
            )

    def check_admission_budget(
        self,
        db: Session,
        *,
        reserve_seconds: int | None = None,
        now: datetime | None = None,
    ) -> None:
        """Read/check pre-admission budget against daily/monthly ceilings & emergency stop."""
        cur = _as_utc(now) or _utcnow()
        req_reserve = self.cfg.async_job_reserve_seconds if reserve_seconds is None else int(reserve_seconds)
        with self._lock:
            ledger = self._lock_ledger_row(db, cur)
            if ledger.vm_state != "deallocated" and ledger.last_billed_at is not None:
                self._accrue_running_time(ledger, cur)
            self._assert_budget_available(ledger, reserve_seconds=req_reserve)

    def reserve_admission_capacity(
        self,
        db: Session,
        *,
        reserve_seconds: int | None = None,
        now: datetime | None = None,
    ) -> int:
        """Atomically verify and reserve capacity inside the current DB transaction."""
        cur = _as_utc(now) or _utcnow()
        req_reserve = self.cfg.async_job_reserve_seconds if reserve_seconds is None else max(0, int(reserve_seconds))
        with self._lock:
            ledger = self._lock_ledger_row(db, cur)
            if ledger.vm_state != "deallocated" and ledger.last_billed_at is not None:
                self._accrue_running_time(ledger, cur)
            self._assert_budget_available(ledger, reserve_seconds=req_reserve)
            ledger.reserved_runtime_seconds += req_reserve
            ledger.updated_at = cur
            db.flush()
            return req_reserve

    def release_reserved_capacity(
        self,
        db: Session,
        *,
        reserved_seconds: int,
        now: datetime | None = None,
    ) -> None:
        """Release previously reserved capacity when a job completes, fails, or is cancelled."""
        if reserved_seconds <= 0:
            return
        cur = _as_utc(now) or _utcnow()
        with self._lock:
            ledger = self._lock_ledger_row(db, cur)
            ledger.reserved_runtime_seconds = max(0, ledger.reserved_runtime_seconds - int(reserved_seconds))
            ledger.updated_at = cur
            db.flush()

    def ensure_worker_started(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        already_reserved_seconds: int = 0,
    ) -> LifecycleDecision:
        """Idempotently start the validation VM if deallocated; DB-locked & single-flight protected."""
        if self._modal_provider:
            raise VMControlError("Modal execution does not start an Azure worker VM.")
        cur = _as_utc(now) or _utcnow()
        with self._lock:
            ledger = self._lock_ledger_row(db, cur)
            if ledger.vm_state != "deallocated" and ledger.last_billed_at is not None:
                self._accrue_running_time(ledger, cur)

            # If caller did not reserve capacity yet, verify budget with default reserve
            check_reserve = 0 if already_reserved_seconds > 0 else self.cfg.async_job_reserve_seconds
            self._assert_budget_available(ledger, reserve_seconds=check_reserve)

            try:
                actual_state = self.control_plane.get_power_state()
            except Exception as exc:
                ledger.last_error = f"Power-state check failed: {exc}"
                ledger.updated_at = cur
                db.commit()
                raise VMControlError(ledger.last_error) from exc

            if actual_state in {"running", "starting"}:
                if ledger.last_billed_at is None:
                    ledger.last_billed_at = cur
                if ledger.last_started_at is None:
                    ledger.last_started_at = cur
                ledger.vm_state = actual_state
                ledger.last_activity_at = cur
                ledger.updated_at = cur
                db.commit()
                return LifecycleDecision(
                    action="noop",
                    vm_state=actual_state,
                    detail=f"Worker already {actual_state}; reused without duplicate startup.",
                )

            # Begin billing cursor before calling ARM start so even a partial/failed startup is accounted
            start_attempt_at = cur
            try:
                self.control_plane.start_vm()
            except Exception as exc:
                # Conservatively account a 60s minimum failed-start penalty if VM may have partially billed
                _accrue_interval_across_boundaries(ledger, start_attempt_at, start_attempt_at + timedelta(seconds=60))
                ledger.vm_state = actual_state
                ledger.last_error = f"VM start failed: {exc}"
                ledger.updated_at = cur
                db.commit()
                raise VMControlError(ledger.last_error) from exc

            ledger.vm_state = "starting"
            ledger.active_boot_id = uuid.uuid4().hex[:12]
            ledger.last_started_at = cur
            ledger.last_billed_at = cur
            ledger.last_activity_at = cur
            ledger.last_error = None
            ledger.updated_at = cur
            db.commit()
            return LifecycleDecision(
                action="started",
                vm_state="starting",
                detail=f"Initiated worker VM startup (boot_id={ledger.active_boot_id}).",
            )

    def record_activity(
        self,
        db: Session,
        *,
        elapsed_seconds: int = 0,
        now: datetime | None = None,
    ) -> WorkerRuntimeLedger:
        """Record job execution activity and accrue wall-clock billable runtime conservatively."""
        cur = _as_utc(now) or _utcnow()
        with self._lock:
            ledger = self._lock_ledger_row(db, cur)
            if self._modal_provider:
                # Claims pass zero; terminal transitions pass the measured job
                # duration. Sum concurrent jobs under the PostgreSQL row lock.
                # Count only the portion in the current UTC day/month; old
                # periods have already rolled over and cannot affect admission.
                elapsed = max(0, int(elapsed_seconds))
                if elapsed:
                    start = cur - timedelta(seconds=elapsed)
                    day_start = cur.replace(hour=0, minute=0, second=0, microsecond=0)
                    month_start = day_start.replace(day=1)
                    ledger.daily_runtime_seconds += int((cur - max(start, day_start)).total_seconds())
                    ledger.monthly_runtime_seconds += int((cur - max(start, month_start)).total_seconds())
                if ledger.last_started_at is None:
                    ledger.last_started_at = cur
                ledger.last_activity_at = cur
                ledger.updated_at = cur
                db.flush()
                return ledger
            if ledger.last_billed_at is not None:
                self._accrue_running_time(ledger, cur)
            elif elapsed_seconds > 0:
                _accrue_interval_across_boundaries(ledger, cur - timedelta(seconds=int(elapsed_seconds)), cur)
                ledger.last_billed_at = cur
            else:
                ledger.last_billed_at = cur
            if ledger.last_started_at is None:
                ledger.last_started_at = cur
            ledger.vm_state = "running"
            ledger.last_activity_at = cur
            ledger.updated_at = cur
            db.flush()
            return ledger

    def set_emergency_stop(
        self,
        db: Session,
        enabled: bool,
        *,
        now: datetime | None = None,
    ) -> LifecycleDecision:
        """Operator emergency kill-switch: blocks new admissions and deallocates if no running jobs.

        Uses `_evaluate_idle_shutdown_unlocked` so there is NEVER a nested-lock deadlock.
        """
        cur = _as_utc(now) or _utcnow()
        with self._lock:
            ledger = self._lock_ledger_row(db, cur)
            ledger.emergency_stop = enabled
            ledger.updated_at = cur
            db.commit()
            if enabled:
                if self._modal_provider:
                    return LifecycleDecision(action="noop", vm_state="deallocated", detail="Modal admissions stopped.")
                return self._evaluate_idle_shutdown_unlocked(db, now=cur, force_if_no_running=True)
            return LifecycleDecision(action="noop", vm_state=ledger.vm_state, detail="Emergency stop cleared.")

    def _evaluate_idle_shutdown_unlocked(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        force_if_no_running: bool = False,
    ) -> LifecycleDecision:
        cur = _as_utc(now) or _utcnow()
        ledger = self._lock_ledger_row(db, cur)

        if self._modal_provider:
            db.commit()
            return LifecycleDecision(action="noop", vm_state="deallocated", detail="Modal has no worker VM to stop.")

        active_count = (
            db.query(AsyncValidationJob)
            .filter(AsyncValidationJob.status.in_(ACTIVE_JOB_STATES))
            .count()
        )
        if active_count > 0:
            if ledger.vm_state != "deallocated" and ledger.last_billed_at is not None:
                self._accrue_running_time(ledger, cur)
                db.commit()
            return LifecycleDecision(
                action="blocked_active_jobs",
                vm_state=ledger.vm_state,
                detail=f"Shutdown blocked: {active_count} job(s) still queued/starting/running.",
            )

        try:
            actual_state = self.control_plane.get_power_state()
        except Exception as exc:
            if ledger.last_billed_at is not None:
                self._accrue_running_time(ledger, cur)
            ledger.last_error = f"Power-state check failed during idle evaluation: {exc}"
            ledger.updated_at = cur
            db.commit()
            return LifecycleDecision(action="failed", vm_state=ledger.vm_state, detail=ledger.last_error)

        if actual_state == "deallocated":
            if ledger.last_billed_at is not None:
                self._accrue_running_time(ledger, cur)
                ledger.last_billed_at = None
            ledger.vm_state = "deallocated"
            ledger.active_boot_id = None
            ledger.updated_at = cur
            db.commit()
            return LifecycleDecision(action="noop", vm_state="deallocated", detail="Worker already deallocated.")

        # VM is still active; accrue wall-clock time up to `cur`
        if ledger.last_billed_at is not None:
            self._accrue_running_time(ledger, cur)
        else:
            ledger.last_billed_at = cur

        last_act = _as_utc(ledger.last_activity_at) or _as_utc(ledger.last_started_at) or cur
        idle_elapsed = max(0.0, (cur - last_act).total_seconds())
        started_at = _as_utc(ledger.last_started_at) or cur
        continuous_elapsed = max(0.0, (cur - started_at).total_seconds())

        should_stop = (
            force_if_no_running
            or ledger.emergency_stop
            or idle_elapsed >= self.cfg.worker_idle_shutdown_seconds
            or continuous_elapsed >= self.cfg.worker_max_continuous_runtime_seconds
        )
        if not should_stop:
            ledger.vm_state = actual_state
            ledger.updated_at = cur
            db.commit()
            return LifecycleDecision(
                action="noop",
                vm_state=actual_state,
                detail=f"Worker warm ({int(idle_elapsed)}s / {self.cfg.worker_idle_shutdown_seconds}s idle).",
            )

        try:
            self.control_plane.deallocate_vm()
            verified_state = self.control_plane.get_power_state()
        except Exception as exc:
            # Keep last_billed_at active because VM may still be running and accruing charges!
            ledger.vm_state = actual_state
            ledger.last_error = f"VM deallocation failed: {exc}"
            ledger.updated_at = cur
            db.commit()
            return LifecycleDecision(action="failed", vm_state=actual_state, detail=ledger.last_error)

        if verified_state != "deallocated":
            # Keep last_billed_at active until verified deallocated
            ledger.vm_state = verified_state
            ledger.last_error = f"Deallocation requested but power state reported '{verified_state}'."
            ledger.updated_at = cur
            db.commit()
            return LifecycleDecision(action="failed", vm_state=verified_state, detail=ledger.last_error)

        ledger.vm_state = "deallocated"
        ledger.active_boot_id = None
        ledger.last_billed_at = None
        ledger.last_error = None
        ledger.updated_at = cur
        db.commit()
        return LifecycleDecision(
            action="deallocated",
            vm_state="deallocated",
            detail=(
                f"Worker deallocated cleanly after {int(idle_elapsed)}s idle "
                f"(daily={ledger.daily_runtime_seconds}s, monthly={ledger.monthly_runtime_seconds}s)."
            ),
        )

    def evaluate_idle_shutdown(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        force_if_no_running: bool = False,
    ) -> LifecycleDecision:
        """Deallocate VM only when idle window expired (or max runtime exceeded) AND zero active jobs exist."""
        with self._lock:
            return self._evaluate_idle_shutdown_unlocked(
                db,
                now=now,
                force_if_no_running=force_if_no_running,
            )

    def reconcile(self, db: Session, *, now: datetime | None = None) -> dict:
        """Event-driven reconciliation loop (invoked by ACA Scheduled Job even when backend scaled to 0).

        1. Checks active queue depth.
        2. If queued/starting jobs exist and VM is deallocated -> starts VM (respecting budget/emergency stop).
        3. If zero active jobs exist -> evaluates idle shutdown and verifies deallocation.
        """
        cur = _as_utc(now) or _utcnow()
        with self._lock:
            active_count = (
                db.query(AsyncValidationJob)
                .filter(AsyncValidationJob.status.in_(ACTIVE_JOB_STATES))
                .count()
            )
            if self._is_remote_provider:
                provider = getattr(self.cfg, "execution_provider", "modal")
                ledger = self._lock_ledger_row(db, cur)
                db.commit()  # Persist idempotent repair of older cloud provider VM cursors.
                return {
                    "action": f"noop_{provider}_provider",
                    "vm_state": ledger.vm_state,
                    "detail": f"{provider.capitalize()} execution provider is VM-independent; Azure worker VM not started.",
                    "active_jobs": active_count,
                    "daily_runtime_seconds": ledger.daily_runtime_seconds,
                    "monthly_runtime_seconds": ledger.monthly_runtime_seconds,
                    "reserved_runtime_seconds": ledger.reserved_runtime_seconds,
                    "emergency_stop": ledger.emergency_stop,
                }
            if active_count > 0:
                try:
                    decision = self.ensure_worker_started(db, now=cur, already_reserved_seconds=1)
                except (VMControlError, BudgetExhaustedError) as exc:
                    decision = LifecycleDecision(action="failed", vm_state="unknown", detail=str(exc))
            else:
                decision = self._evaluate_idle_shutdown_unlocked(db, now=cur)

            ledger = self._lock_ledger_row(db, cur)
            return {
                "action": decision.action,
                "vm_state": decision.vm_state,
                "detail": decision.detail,
                "active_jobs": active_count,
                "daily_runtime_seconds": ledger.daily_runtime_seconds,
                "monthly_runtime_seconds": ledger.monthly_runtime_seconds,
                "reserved_runtime_seconds": ledger.reserved_runtime_seconds,
                "emergency_stop": ledger.emergency_stop,
            }
