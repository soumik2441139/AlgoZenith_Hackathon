"""PostgreSQL-backed transactional AI spending & per-actor quota ledger.

Replaces mutable JSON / object-storage ledgers so multi-replica or scale-to-zero
Azure Container Apps deployments preserve:
  - Per-actor daily request ceilings
  - Global daily request & monthly USD expenditure ceilings
  - Atomic pre-reservation (`SELECT ... FOR UPDATE` on PostgreSQL) BEFORE every
    provider transport attempt, retry, or repair call
  - Conservative settlement when provider billing outcome is uncertain (reserved amount
    is retained as spent rather than refunded)
  - Fail-closed behavior on any database/storage error
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from database.models import AISpendLedger


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AISpendDeniedError(RuntimeError):
    """Raised fail-closed when AI spending/quota limits are exceeded or ledger storage fails."""


@dataclass(frozen=True)
class SpendReservation:
    actor_id: str
    day_window: str
    month_window: str
    reserved_usd: float
    attempt_kind: str  # primary | retry | repair


class PostgresAISpendLedger:
    """Transactional ACID AI spending guard backed by `ai_spend_ledger`."""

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
        """Atomically reserve quota + USD before any provider transport attempt (primary, retry, or repair)."""
        if not actor_id or not actor_id.strip():
            raise AISpendDeniedError("Authenticated or scoped actor_id is required for AI reservation.")
        if not math.isfinite(estimated_usd) or estimated_usd < 0:
            raise AISpendDeniedError("Invalid non-finite or negative estimated_usd.")

        cur = now or _utcnow()
        day_w = f"day:{cur.strftime('%Y-%m-%d')}"
        month_w = f"month:{cur.strftime('%Y-%m')}"
        actor_scope = f"actor:{actor_id.strip()}"

        try:
            # Lock in deterministic canonical key order to prevent deadlocks across concurrent workers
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
            db.commit()
            return SpendReservation(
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
        reservation: SpendReservation,
        *,
        actual_usd: float | None,
        billing_outcome: str = "confirmed",  # confirmed | unknown | definitely_unbilled
        now: datetime | None = None,
    ) -> dict[str, float]:
        """Settle a prior reservation conservatively.

        - `confirmed`: releases reservation and adds `actual_usd` (or `reserved_usd` if None).
        - `unknown`: (e.g. network timeout after HTTP send) conservatively charges full `reserved_usd`!
        - `definitely_unbilled`: (e.g. local validation error before transport) releases reservation with $0 spent.
        """
        cur = now or _utcnow()
        try:
            g_month = self._lock_row(db, "global", reservation.month_window, cur)
            g_month.reserved_usd = round(max(0.0, g_month.reserved_usd - reservation.reserved_usd), 8)
            if billing_outcome == "definitely_unbilled":
                charge = 0.0
            elif billing_outcome == "unknown" or actual_usd is None:
                charge = reservation.reserved_usd
            else:
                charge = max(0.0, float(actual_usd))
            g_month.spent_usd = round(g_month.spent_usd + charge, 8)
            g_month.updated_at = cur
            db.commit()
            return {
                "charged_usd": charge,
                "monthly_spent_usd": g_month.spent_usd,
                "monthly_reserved_usd": g_month.reserved_usd,
            }
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            raise AISpendDeniedError(f"AI spend settlement failed closed: {exc}") from exc
