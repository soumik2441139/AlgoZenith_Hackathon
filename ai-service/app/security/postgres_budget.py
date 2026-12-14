"""PostgreSQL-backed transactional AI budget guard for standalone `ai-service` deployments (H2).

Self-contained inside `ai-service` (zero cross-package import of `backend/` or `database/`),
operating against the exact `ai_spend_ledger` and `ai_spend_reservations` tables with:
  - Row-level locking (`SELECT ... FOR UPDATE`) on PostgreSQL (and atomic SQLite transactions in tests)
  - Separate per-attempt reservation IDs for primary, retry, and repair calls
  - Idempotent settlement with conservative unknown-billing retention
  - User-isolated LRU response cache (`cache_key`, `get_cached`, `put_cached`)
  - Fail-closed behavior when the database is unreachable or unconfigured
"""

from __future__ import annotations

import hashlib
import math
import threading
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.security.budget import estimate_cost_usd

_META = MetaData()

ai_spend_ledger_table = Table(
    "ai_spend_ledger",
    _META,
    Column("scope_key", String(128), primary_key=True),
    Column("window_key", String(32), primary_key=True),
    Column("request_count", Integer, nullable=False, default=0),
    Column("reserved_usd", Float, nullable=False, default=0.0),
    Column("spent_usd", Float, nullable=False, default=0.0),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

ai_spend_reservations_table = Table(
    "ai_spend_reservations",
    _META,
    Column("reservation_id", String(64), primary_key=True),
    Column("actor_id", String(128), nullable=False),
    Column("day_window", String(32), nullable=False),
    Column("month_window", String(32), nullable=False),
    Column("attempt_kind", String(32), nullable=False, default="primary"),
    Column("reserved_usd", Float, nullable=False),
    Column("actual_usd", Float, nullable=True),
    Column("status", String(32), nullable=False, default="reserved"),
    Column("billing_outcome", String(32), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("settled_at", DateTime(timezone=True), nullable=True),
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_url(url: str) -> str:
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    return url


class FailClosedBudgetGuard:
    """Fail-closed guard returned when `AI_BUDGET_BACKEND=postgres` lacks a valid database URL."""

    backend_name = "postgres_unconfigured"

    def __init__(self, reason: str, *, cache_max_entries: int = 256) -> None:
        self._reason = reason
        self.cache_max_entries = cache_max_entries
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, Any] = OrderedDict()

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
        user_scope: str,
        *,
        estimated_prompt_tokens: int,
        estimated_completion_tokens: int,
        attempt_kind: str = "primary",
    ) -> tuple[bool, str, float, str | None]:
        return False, self._reason, 0.0, None

    def reserve_live_call(
        self,
        user_scope: str,
        *,
        estimated_prompt_tokens: int,
        estimated_completion_tokens: int,
    ) -> tuple[bool, str, float]:
        return False, self._reason, 0.0

    def reconcile_reservation(
        self,
        *,
        reservation_id: str | None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        billing_outcome: str = "known",
    ) -> bool:
        return False

    def reconcile_usage(self, *, reserved_usd: float, prompt_tokens: int, completion_tokens: int) -> None:
        return None

    def snapshot(self) -> dict[str, Any]:
        return {
            "backend": self.backend_name,
            "state_error": True,
            "reason": self._reason,
        }


class PostgresAIBudgetGuard:
    """Durable SQLAlchemy/PostgreSQL AI budget guard implementing the full `AIBudgetGuard` protocol."""

    backend_name = "postgres"

    def __init__(
        self,
        *,
        database_url: str,
        daily_request_limit: int = 200,
        per_user_daily_limit: int = 30,
        monthly_budget_usd: float = 0.25,
        cache_max_entries: int = 256,
        engine: Engine | None = None,
    ) -> None:
        self.daily_request_limit = daily_request_limit
        self.per_user_daily_limit = per_user_daily_limit
        self.monthly_budget_usd = monthly_budget_usd
        self.cache_max_entries = cache_max_entries
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, Any] = OrderedDict()

        if engine is not None:
            self._engine = engine
        else:
            norm_url = _normalize_url(database_url.strip())
            connect_args = {"check_same_thread": False} if norm_url.startswith("sqlite") else {}
            self._engine = create_engine(norm_url, pool_pre_ping=True, future=True, connect_args=connect_args)

        self._session_factory = sessionmaker(bind=self._engine, autoflush=False, autocommit=False, future=True)
        # Ensure tables exist (idempotent; production uses Alembic 0005/0006)
        _META.create_all(self._engine)

    def _get_or_create_row(self, db: Session, scope_key: str, window_key: str, now: datetime) -> dict[str, Any]:
        is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
        stmt = select(ai_spend_ledger_table).where(
            ai_spend_ledger_table.c.scope_key == scope_key,
            ai_spend_ledger_table.c.window_key == window_key,
        )
        if is_pg:
            stmt = stmt.with_for_update()
        row = db.execute(stmt).mappings().first()
        if row is not None:
            return dict(row)
        db.execute(
            ai_spend_ledger_table.insert().values(
                scope_key=scope_key,
                window_key=window_key,
                request_count=0,
                reserved_usd=0.0,
                spent_usd=0.0,
                updated_at=now,
            )
        )
        db.flush()
        row = db.execute(stmt).mappings().first()
        assert row is not None
        return dict(row)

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
        user_scope: str,
        *,
        estimated_prompt_tokens: int,
        estimated_completion_tokens: int,
        attempt_kind: str = "primary",
    ) -> tuple[bool, str, float, str | None]:
        est_usd = estimate_cost_usd(estimated_prompt_tokens, estimated_completion_tokens)
        if not math.isfinite(est_usd) or est_usd < 0:
            return False, "invalid_estimate", 0.0, None

        now = _utcnow()
        day_window = f"day:{now.strftime('%Y-%m-%d')}"
        month_window = f"month:{now.strftime('%Y-%m')}"
        actor_scope = f"actor:{user_scope or 'anonymous'}"

        try:
            with self._session_factory() as db:
                if db.bind is not None and db.bind.dialect.name == "sqlite":
                    db.execute(text("BEGIN IMMEDIATE"))
                global_day = self._get_or_create_row(db, "global", day_window, now)
                actor_day = self._get_or_create_row(db, actor_scope, day_window, now)
                global_month = self._get_or_create_row(db, "global", month_window, now)

                if global_day["request_count"] + 1 > self.daily_request_limit:
                    db.rollback()
                    return False, "daily_global_limit_reached", 0.0, None
                if actor_day["request_count"] + 1 > self.per_user_daily_limit:
                    db.rollback()
                    return False, "per_user_daily_limit_reached", 0.0, None
                projected_month = float(global_month["spent_usd"]) + float(global_month["reserved_usd"]) + est_usd
                if projected_month > self.monthly_budget_usd + 1e-12:
                    db.rollback()
                    return False, "monthly_budget_usd_reached", 0.0, None

                res_id = f"aires_{uuid.uuid4().hex[:16]}"
                db.execute(
                    ai_spend_ledger_table.update()
                    .where(
                        ai_spend_ledger_table.c.scope_key == "global",
                        ai_spend_ledger_table.c.window_key == day_window,
                    )
                    .values(request_count=global_day["request_count"] + 1, updated_at=now)
                )
                db.execute(
                    ai_spend_ledger_table.update()
                    .where(
                        ai_spend_ledger_table.c.scope_key == actor_scope,
                        ai_spend_ledger_table.c.window_key == day_window,
                    )
                    .values(request_count=actor_day["request_count"] + 1, updated_at=now)
                )
                db.execute(
                    ai_spend_ledger_table.update()
                    .where(
                        ai_spend_ledger_table.c.scope_key == "global",
                        ai_spend_ledger_table.c.window_key == month_window,
                    )
                    .values(
                        request_count=global_month["request_count"] + 1,
                        reserved_usd=float(global_month["reserved_usd"]) + est_usd,
                        updated_at=now,
                    )
                )
                db.execute(
                    ai_spend_reservations_table.insert().values(
                        reservation_id=res_id,
                        actor_id=user_scope or "anonymous",
                        day_window=day_window,
                        month_window=month_window,
                        attempt_kind=attempt_kind,
                        reserved_usd=est_usd,
                        actual_usd=None,
                        status="reserved",
                        billing_outcome=None,
                        created_at=now,
                        settled_at=None,
                    )
                )
                db.commit()
                return True, "ok", est_usd, res_id
        except Exception:
            return False, "budget_storage_unavailable", 0.0, None

    def reserve_live_call(
        self,
        user_scope: str,
        *,
        estimated_prompt_tokens: int,
        estimated_completion_tokens: int,
    ) -> tuple[bool, str, float]:
        allowed, reason, est_usd, _ = self.reserve_live_call_with_id(
            user_scope,
            estimated_prompt_tokens=estimated_prompt_tokens,
            estimated_completion_tokens=estimated_completion_tokens,
            attempt_kind="primary",
        )
        return allowed, reason, est_usd

    def reconcile_reservation(
        self,
        *,
        reservation_id: str | None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        billing_outcome: str = "known",
    ) -> bool:
        if not reservation_id:
            return False
        now = _utcnow()
        try:
            with self._session_factory() as db:
                if db.bind is not None and db.bind.dialect.name == "sqlite":
                    db.execute(text("BEGIN IMMEDIATE"))
                is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
                res_stmt = select(ai_spend_reservations_table).where(
                    ai_spend_reservations_table.c.reservation_id == reservation_id
                )
                if is_pg:
                    res_stmt = res_stmt.with_for_update()
                res_row = db.execute(res_stmt).mappings().first()
                if res_row is None or res_row["status"] != "reserved":
                    db.rollback()
                    return False

                reserved_usd = float(res_row["reserved_usd"])
                if billing_outcome in {"known", "confirmed"} and prompt_tokens is not None and completion_tokens is not None:
                    if prompt_tokens < 0 or completion_tokens < 0:
                        db.rollback()
                        return False
                    actual_usd = estimate_cost_usd(prompt_tokens, completion_tokens)
                elif billing_outcome == "known_zero":
                    actual_usd = 0.0
                else:
                    # Conservative unknown-billing retention
                    actual_usd = reserved_usd

                if not math.isfinite(actual_usd) or actual_usd < 0:
                    db.rollback()
                    return False

                month_row = self._get_or_create_row(db, "global", res_row["month_window"], now)
                new_reserved = max(0.0, float(month_row["reserved_usd"]) - reserved_usd)
                new_spent = float(month_row["spent_usd"]) + actual_usd
                db.execute(
                    ai_spend_ledger_table.update()
                    .where(
                        ai_spend_ledger_table.c.scope_key == "global",
                        ai_spend_ledger_table.c.window_key == res_row["month_window"],
                    )
                    .values(reserved_usd=new_reserved, spent_usd=new_spent, updated_at=now)
                )
                db.execute(
                    ai_spend_reservations_table.update()
                    .where(ai_spend_reservations_table.c.reservation_id == reservation_id)
                    .values(
                        actual_usd=actual_usd,
                        status="settled",
                        billing_outcome=billing_outcome,
                        settled_at=now,
                    )
                )
                db.commit()
                return True
        except Exception:
            return False

    def reconcile_usage(self, *, reserved_usd: float, prompt_tokens: int, completion_tokens: int) -> None:
        # Legacy non-ID path is a safe no-op; per-attempt transport uses reconcile_reservation()
        return None

    def snapshot(self) -> dict[str, Any]:
        now = _utcnow()
        day_window = f"day:{now.strftime('%Y-%m-%d')}"
        month_window = f"month:{now.strftime('%Y-%m')}"
        try:
            with self._session_factory() as db:
                g_day = db.execute(
                    select(ai_spend_ledger_table).where(
                        ai_spend_ledger_table.c.scope_key == "global",
                        ai_spend_ledger_table.c.window_key == day_window,
                    )
                ).mappings().first()
                g_month = db.execute(
                    select(ai_spend_ledger_table).where(
                        ai_spend_ledger_table.c.scope_key == "global",
                        ai_spend_ledger_table.c.window_key == month_window,
                    )
                ).mappings().first()
                spent = float(g_month["spent_usd"]) if g_month else 0.0
                reserved = float(g_month["reserved_usd"]) if g_month else 0.0
                return {
                    "backend": self.backend_name,
                    "day_key": now.strftime("%Y-%m-%d"),
                    "month_key": now.strftime("%Y-%m"),
                    "daily_global_requests": int(g_day["request_count"]) if g_day else 0,
                    "daily_request_limit": self.daily_request_limit,
                    "per_user_daily_limit": self.per_user_daily_limit,
                    "application_estimated_usd": round(spent + reserved, 6),
                    "spent_usd": round(spent, 6),
                    "reserved_usd": round(reserved, 6),
                    "monthly_budget_usd": self.monthly_budget_usd,
                    "state_error": False,
                }
        except Exception as exc:
            return {
                "backend": self.backend_name,
                "state_error": True,
                "error": str(exc)[:200],
            }
