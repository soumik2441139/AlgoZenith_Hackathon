"""PostgreSQL-backed transactional AI spending & per-actor quota ledger with idempotent reservations.

Provides:
  - `PostgresAISpendLedger`: ACID row-locked reservations (`SELECT ... FOR UPDATE`) with unique
    `reservation_id`s persisted in `ai_spend_reservations`.
  - Duplicate settlement rejection (`DuplicateSettlementError`) and invalid billing amount rejection.
  - Conservative settlement when provider billing outcome is uncertain (`unknown` retains full reserved USD).
  - `PostgresBudgetGuardAdapter`: Drop-in adapter compatible with `OpenAICompatProvider.generate_json_budgeted`
    so every primary request, retry, and repair call reserves and settles against PostgreSQL.
"""

from __future__ import annotations

import hashlib
import math
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from database.models import AISpendLedger, AISpendReservationRecord

DEFAULT_INPUT_USD_PER_1M = 0.30
DEFAULT_OUTPUT_USD_PER_1M = 1.20


def estimate_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    return (
        max(0, prompt_tokens) * (DEFAULT_INPUT_USD_PER_1M / 1_000_000.0)
        + max(0, completion_tokens) * (DEFAULT_OUTPUT_USD_PER_1M / 1_000_000.0)
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AISpendDeniedError(RuntimeError):
    """Raised fail-closed when AI spending/quota limits are exceeded or ledger storage fails."""


class DuplicateSettlementError(AISpendDeniedError):
    """Raised when an already-settled reservation_id is settled a second time."""


@dataclass(frozen=True)
class SpendReservation:
    reservation_id: str
    actor_id: str
    day_window: str
    month_window: str
    reserved_usd: float
    attempt_kind: str  # primary | retry | repair


class PostgresAISpendLedger:
    """Transactional ACID AI spending guard backed by `ai_spend_ledger` & `ai_spend_reservations`."""

    def __init__(
        self,
        *,
        daily_global_limit: int = 200,
        daily_actor_limit: int = 30,
        monthly_budget_usd: float = 0.25,
    ) -> None:
        self.daily_global_limit = daily_global_limit
        self.daily_actor_limit = daily_actor_limit
        self.monthly_budget_usd = monthly_budget_usd

    @staticmethod
    def _lock_row(db: Session, scope_key: str, window_key: str, now: datetime) -> AISpendLedger:
        dialect = db.bind.dialect.name if db.bind is not None else ""
        q = db.query(AISpendLedger).filter(
            AISpendLedger.scope_key == scope_key,
            AISpendLedger.window_key == window_key,
        )
        if dialect in {"postgresql", "mysql", "oracle", "mssql"}:
            q = q.with_for_update()
        row = q.first()
        if row is None:
            row = AISpendLedger(
                scope_key=scope_key,
                window_key=window_key,
                request_count=0,
                reserved_usd=0.0,
                spent_usd=0.0,
                updated_at=now,
            )
            db.add(row)
            db.flush()
        return row

    def reserve(
        self,
        db: Session,
        *,
        actor_id: str,
        estimated_usd: float,
        attempt_kind: str = "primary",
        now: datetime | None = None,
    ) -> SpendReservation:
        """Atomically reserve quota + USD with a unique `reservation_id` before any transport attempt."""
        if not actor_id or not actor_id.strip():
            raise AISpendDeniedError("Authenticated or scoped actor_id is required for AI reservation.")
        if not math.isfinite(estimated_usd) or estimated_usd < 0:
            raise AISpendDeniedError("Invalid non-finite or negative estimated_usd.")

        cur = now or _utcnow()
        day_w = f"day:{cur.strftime('%Y-%m-%d')}"
        month_w = f"month:{cur.strftime('%Y-%m')}"
        actor_scope = f"actor:{actor_id.strip()}"
        res_id = f"res_{uuid.uuid4().hex[:16]}"

        try:
            g_day = self._lock_row(db, "global", day_w, cur)
            g_month = self._lock_row(db, "global", month_w, cur)
            a_day = self._lock_row(db, actor_scope, day_w, cur)

            if g_day.request_count + 1 > self.daily_global_limit:
                db.rollback()
                raise AISpendDeniedError(
                    f"Global daily AI request ceiling reached ({g_day.request_count}/{self.daily_global_limit})."
                )
            if a_day.request_count + 1 > self.daily_actor_limit:
                db.rollback()
                raise AISpendDeniedError(
                    f"Per-actor daily AI request ceiling reached ({a_day.request_count}/{self.daily_actor_limit})."
                )
            projected_usd = g_month.spent_usd + g_month.reserved_usd + estimated_usd
            if projected_usd > self.monthly_budget_usd + 1e-12:
                db.rollback()
                raise AISpendDeniedError(
                    f"Monthly AI USD ceiling exceeded (projected ${projected_usd:.6f} > ${self.monthly_budget_usd:.6f})."
                )

            g_day.request_count += 1
            g_day.updated_at = cur
            a_day.request_count += 1
            a_day.updated_at = cur
            g_month.request_count += 1
            g_month.reserved_usd = round(g_month.reserved_usd + estimated_usd, 8)
            g_month.updated_at = cur

            db.add(
                AISpendReservationRecord(
                    reservation_id=res_id,
                    actor_id=actor_id.strip(),
                    day_window=day_w,
                    month_window=month_w,
                    attempt_kind=attempt_kind,
                    reserved_usd=estimated_usd,
                    status="reserved",
                    created_at=cur,
                )
            )
            db.commit()
            return SpendReservation(
                reservation_id=res_id,
                actor_id=actor_id.strip(),
                day_window=day_w,
                month_window=month_w,
                reserved_usd=estimated_usd,
                attempt_kind=attempt_kind,
            )
        except AISpendDeniedError:
            raise
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            raise AISpendDeniedError(f"AI spend ledger failed closed on storage error: {exc}") from exc

    def settle(
        self,
        db: Session,
        reservation: SpendReservation | str,
        *,
        actual_usd: float | None,
        billing_outcome: str = "confirmed",  # confirmed | unknown | definitely_unbilled
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Settle a unique reservation_id idempotently; reject duplicate settlement & invalid amounts."""
        if billing_outcome not in {"confirmed", "unknown", "definitely_unbilled"}:
            raise ValueError(f"Invalid billing_outcome: {billing_outcome!r}")
        if actual_usd is not None and (not math.isfinite(actual_usd) or actual_usd < 0):
            raise ValueError(f"Invalid negative or non-finite actual_usd: {actual_usd!r}")

        res_id = reservation.reservation_id if isinstance(reservation, SpendReservation) else str(reservation)
        cur = now or _utcnow()

        try:
            dialect = db.bind.dialect.name if db.bind is not None else ""
            q = db.query(AISpendReservationRecord).filter(AISpendReservationRecord.reservation_id == res_id)
            if dialect in {"postgresql", "mysql", "oracle", "mssql"}:
                q = q.with_for_update()
            rec = q.first()
            if rec is None:
                db.rollback()
                raise AISpendDeniedError(f"Unknown AI spend reservation_id: {res_id}")
            if rec.status == "settled":
                db.rollback()
                raise DuplicateSettlementError(f"Reservation '{res_id}' was already settled.")

            g_month = self._lock_row(db, "global", rec.month_window, cur)
            g_month.reserved_usd = round(max(0.0, g_month.reserved_usd - rec.reserved_usd), 8)
            if billing_outcome == "definitely_unbilled":
                charge = 0.0
            elif billing_outcome == "unknown" or actual_usd is None:
                charge = rec.reserved_usd
            else:
                charge = float(actual_usd)
            g_month.spent_usd = round(g_month.spent_usd + charge, 8)
            g_month.updated_at = cur

            rec.actual_usd = charge
            rec.status = "settled"
            rec.billing_outcome = billing_outcome
            rec.settled_at = cur
            db.commit()
            return {
                "reservation_id": res_id,
                "charged_usd": charge,
                "monthly_spent_usd": g_month.spent_usd,
                "monthly_reserved_usd": g_month.reserved_usd,
            }
        except (AISpendDeniedError, ValueError):
            raise
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            raise AISpendDeniedError(f"AI spend settlement failed closed: {exc}") from exc


class PostgresBudgetGuardAdapter:
    """Drop-in `AIBudgetGuard`-compatible wrapper wiring `OpenAICompatProvider` to PostgreSQL."""

    def __init__(
        self,
        session_factory: sessionmaker,
        ledger: PostgresAISpendLedger,
        *,
        cache_max_entries: int = 256,
    ) -> None:
        self._session_factory = session_factory
        self._ledger = ledger
        self.cache_max_entries = cache_max_entries
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, Any] = OrderedDict()
        self.last_reservation_id: str | None = None

    def cache_key(self, user_scope: str, problem_id: str, source_code: str) -> str:
        raw = f"{user_scope}::{problem_id}::{source_code}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def get_cached(self, user_scope: str, task_name: str, key: str) -> Any | None:
        if self.cache_max_entries <= 0:
            return None
        scoped = f"{user_scope}:{task_name}:{key}"
        with self._lock:
            val = self._cache.get(scoped)
            if val is not None:
                self._cache.move_to_end(scoped)
            return val

    def put_cached(self, user_scope: str, task_name: str, key: str, value: Any) -> None:
        if self.cache_max_entries <= 0:
            return
        scoped = f"{user_scope}:{task_name}:{key}"
        with self._lock:
            self._cache[scoped] = value
            self._cache.move_to_end(scoped)
            while len(self._cache) > self.cache_max_entries:
                self._cache.popitem(last=False)

    def reserve_live_call_with_id(
        self,
        user_scope: str | None = None,
        *,
        estimated_prompt_tokens: int = 800,
        estimated_completion_tokens: int = 600,
        attempt_kind: str = "primary",
    ) -> tuple[bool, str | None, float, str | None]:
        est_usd = estimate_cost_usd(estimated_prompt_tokens, estimated_completion_tokens)
        with self._session_factory() as db:
            try:
                res = self._ledger.reserve(
                    db,
                    actor_id=user_scope or "anonymous",
                    estimated_usd=est_usd,
                    attempt_kind=attempt_kind,
                )
                self.last_reservation_id = res.reservation_id
                return True, None, res.reserved_usd, res.reservation_id
            except AISpendDeniedError as exc:
                return False, str(exc), 0.0, None

    def reserve_live_call(
        self,
        user_scope: str | None = None,
        *,
        estimated_prompt_tokens: int = 800,
        estimated_completion_tokens: int = 600,
    ) -> tuple[bool, str | None, float]:
        allowed, reason, est_usd, _ = self.reserve_live_call_with_id(
            user_scope,
            estimated_prompt_tokens=estimated_prompt_tokens,
            estimated_completion_tokens=estimated_completion_tokens,
        )
        return allowed, reason, est_usd

    def reconcile_reservation(
        self,
        *,
        reservation_id: str,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        billing_outcome: str = "confirmed",
    ) -> float:
        actual = (
            estimate_cost_usd(prompt_tokens, completion_tokens)
            if prompt_tokens is not None and completion_tokens is not None
            else None
        )
        with self._session_factory() as db:
            res = self._ledger.settle(db, reservation_id, actual_usd=actual, billing_outcome=billing_outcome)
            return float(res["charged_usd"])

    def reconcile_usage(
        self,
        *,
        reserved_usd: float,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> float:
        if not self.last_reservation_id:
            return estimate_cost_usd(prompt_tokens, completion_tokens)
        return self.reconcile_reservation(
            reservation_id=self.last_reservation_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            billing_outcome="confirmed",
        )
