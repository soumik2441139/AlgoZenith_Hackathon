"""Optional Modal Sandboxes execution adapter implementing `SandboxRunner`.

Security & Execution Integrity Invariants:
  - Uses Modal's gVisor user-space kernel isolation with IRREVOCABLE `block_network=True`.
  - Enforces explicit hard CPU & memory ceilings via Modal's `(request, limit)` tuples:
    `cpu=(1.0, 1.0)` and `memory=(512, 512)` (compile) / `(128, 128)` (run) — no bursting (H6).
  - Runs the trusted CodeDNA sandbox image & `/usr/local/lib/codedna-sandbox.py` launcher
    protocol (ELF verification, START_MARKER check, 16 KiB output caps, subprocess timeout).
  - Enforces immutable digest-pinned image references (`@sha256:<64 hex>`) in production.
  - Strictly bounded chunked output reading — fails closed on streams that do not support
    bounded `read(n)` (never calls unbounded `read()`) (M1).
  - Bounds sandbox creation separately from program execution, under the workflow deadline.
    Stdin, wait, and bounded output reads share the execution deadline (H7).
  - Persists failed termination records (`sandbox_cleanup_failures`) for retry/auditing (H7).
  - Shared transactional pre-admission spending guard (`DatabaseModalSpendGuard`) safe across
    concurrent processes and restarts; fails closed in production if durable storage is absent (H5).
  - Passes an explicit EMPTY environment (`env={}`) into every sandbox — zero secrets exposed.
  - Fails closed whenever credentials, digest policy, spending cap, or SDK checks fail.

NOTE: Offline tests exercise this adapter via mocked SDK factories only.
Live Modal sandbox execution requires a separately authorized staging run.
"""

from __future__ import annotations

import json
import base64
import logging
import math
import os
import re
import struct
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .execution import (
    ARTIFACT_LIMIT,
    OUTPUT_LIMIT,
    SOURCE_LIMIT,
    START_MARKER,
)
from .inputs import MAX_STDIN_BYTES
from .models import ExecutionResult
from .modal_wire import WIRE_COMPILE_AND_RUN_BATCH_WRAPPER, WIRE_WRAPPER

_LOG = logging.getLogger(__name__)
_DIGEST_REF_RE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")

# Modal Sandbox non-preemptible 3x rates (USD/sec)
MODAL_SB_CPU_USD_PER_SEC = 0.00003942
MODAL_SB_MEM_USD_PER_GIB_SEC = 0.00000667
MODAL_CPU_HARD_TUPLE = (1.0, 1.0)
MODAL_STARTUP_DEADLINE_SECONDS = 45.0
MODAL_REMOTE_IO_OVERHEAD_SECONDS = 12.0


class UnsupportedStreamError(RuntimeError):
    """Raised when a stream does not support bounded reads (fail-closed, M1)."""


class _OperationDeadlineExceeded(TimeoutError):
    """Raised when a blocking SDK/control operation exceeds the remaining wall-clock deadline (H7)."""


def _infra_error(message: str) -> ExecutionResult:
    return ExecutionResult(status="infrastructure_error", stderr=message)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _run_with_deadline(fn: Callable[[], Any], deadline: float, op_name: str,
                       on_late_result: Callable[[Any], None] | None = None) -> Any:
    """Execute a blocking SDK/control call bounded by one overall wall-clock deadline (H7)."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _OperationDeadlineExceeded(f"Modal sandbox {op_name} exceeded wall-clock deadline.")

    result_box: list[Any] = []
    error_box: list[BaseException] = []
    done = threading.Event()
    state_lock = threading.Lock()
    abandoned = [False]

    def _target() -> None:
        try:
            result = fn()
            with state_lock:
                late = abandoned[0]
                if not late:
                    result_box.append(result)
                done.set()
            if late and on_late_result is not None:
                on_late_result(result)
        except BaseException as exc:  # pragma: no cover - propagated to caller
            error_box.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=_target, daemon=True, name=f"modal-{op_name}")
    worker.start()
    finished = done.wait(timeout=remaining)
    if not finished:
        with state_lock:
            if not done.is_set():
                abandoned[0] = True
                raise _OperationDeadlineExceeded(f"Modal sandbox {op_name} stalled past wall-clock deadline.")
    if error_box:
        raise error_box[0]
    return result_box[0] if result_box else None


def _read_bounded_stream(stream: Any, limit: int, chunk_size: int = 4096) -> tuple[bytes, bool]:
    """Read at most `limit` bytes from a Modal/binary stream without ever buffering unbounded output (M1).

    Fail-closed:
      - Rejects streams whose `.read()` does not accept a byte-count argument `read(n)` (no bare `read()` fallback).
      - Accepts `bytes` / `bytearray` / `str`, chunked `read(n)` streams, and iterable chunk streams.
    """
    if stream is None:
        return b"", False
    if isinstance(stream, (bytes, bytearray)):
        raw = bytes(stream)
        return raw[:limit], len(raw) > limit
    if isinstance(stream, str):
        raw = stream.encode("utf-8", errors="replace")
        return raw[:limit], len(raw) > limit

    buf = bytearray()
    overflowed = False
    read_fn = getattr(stream, "read", None)

    if callable(read_fn):
        try:
            while True:
                remaining = (limit - len(buf)) + 1
                piece = read_fn(min(chunk_size, remaining))
                if not piece:
                    break
                raw_piece = piece.encode("utf-8", errors="replace") if isinstance(piece, str) else bytes(piece)
                if len(buf) + len(raw_piece) > limit:
                    take = max(0, limit - len(buf))
                    buf.extend(raw_piece[:take])
                    overflowed = True
                    break
                buf.extend(raw_piece)
            return bytes(buf), overflowed
        except TypeError as exc:
            # M1: NEVER fall back to unbounded bare read_fn()
            if buf or not hasattr(stream, "__iter__"):
                raise UnsupportedStreamError(
                    f"Stream {type(stream).__name__}.read() does not accept a byte bound (refusing unbounded read)."
                ) from exc
            # Modal StreamReader provides whole-stream read() plus bounded chunk
            # iteration. Never call its unbounded read; use the iterator below.

    # Iterable chunk stream (Modal StreamReader protocol)
    try:
        iterator = iter(stream)
    except TypeError as exc:
        raise UnsupportedStreamError(
            f"Stream {type(stream).__name__} supports neither bounded read(n) nor chunk iteration."
        ) from exc

    max_single_chunk = max(chunk_size * 8, limit + 1)
    for chunk in iterator:
        raw_chunk = chunk.encode("utf-8", errors="replace") if isinstance(chunk, str) else bytes(chunk)
        if len(raw_chunk) > max_single_chunk:
            take = max(0, limit - len(buf))
            buf.extend(raw_chunk[:take])
            overflowed = True
            break
        if len(buf) + len(raw_chunk) > limit:
            take = max(0, limit - len(buf))
            buf.extend(raw_chunk[:take])
            overflowed = True
            break
        buf.extend(raw_chunk)
    return bytes(buf), overflowed


def _normalize_db_url(url: str) -> str:
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    return url


class DatabaseModalSpendGuard:
    """Shared transactional SQLAlchemy spending guard for Modal Sandboxes (H5).

    Uses `SELECT ... FOR UPDATE` on PostgreSQL and `BEGIN IMMEDIATE` on SQLite so
    concurrent worker processes and restarts never exceed or overwrite the monthly cap.
    """

    def __init__(
        self,
        *,
        database_url: str,
        max_monthly_usd: float = 4.0,
        provider: str = "modal",
    ) -> None:
        from sqlalchemy import (
            Boolean,
            Column,
            DateTime,
            Float,
            Integer,
            MetaData,
            String,
            Table,
            Text,
            create_engine,
        )
        from sqlalchemy.orm import sessionmaker

        self.max_monthly_usd = max(0.0, float(max_monthly_usd))
        self.provider = provider
        self._meta = MetaData()
        self._ledger_tbl = Table(
            "execution_spend_ledger",
            self._meta,
            Column("provider", String(32), primary_key=True),
            Column("day_utc", String(16), nullable=False),
            Column("month_utc", String(16), nullable=False),
            Column("daily_usd", Float, nullable=False, default=0.0),
            Column("monthly_usd", Float, nullable=False, default=0.0),
            Column("daily_invocations", Integer, nullable=False, default=0),
            Column("monthly_invocations", Integer, nullable=False, default=0),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        self._res_tbl = Table(
            "execution_spend_reservations",
            self._meta,
            Column("reservation_id", String(64), primary_key=True),
            Column("provider", String(32), nullable=False),
            Column("day_utc", String(16), nullable=False),
            Column("month_utc", String(16), nullable=False),
            Column("reserved_usd", Float, nullable=False),
            Column("settled_usd", Float, nullable=True),
            Column("status", String(32), nullable=False, default="reserved"),
            Column("created_at", DateTime(timezone=True), nullable=False),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        self._cleanup_tbl = Table(
            "sandbox_cleanup_failures",
            self._meta,
            Column("id", Integer, primary_key=True, autoincrement=True),
            Column("provider", String(32), nullable=False),
            Column("sandbox_id", String(128), nullable=False),
            Column("error_message", Text, nullable=False),
            Column("attempts", Integer, nullable=False, default=1),
            Column("resolved", Boolean, nullable=False, default=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )

        norm_url = _normalize_db_url(database_url.strip())
        connect_args = {"check_same_thread": False, "timeout": 30} if norm_url.startswith("sqlite") else {}
        self._engine = create_engine(norm_url, pool_pre_ping=True, future=True, connect_args=connect_args)
        self._session_factory = sessionmaker(bind=self._engine, autoflush=False, autocommit=False, future=True)
        self._settled_lock = threading.Lock()
        self._settled_ids: set[str] = set()
        self._corrupt = False
        try:
            self._meta.create_all(self._engine)
        except Exception:
            self._corrupt = True

    def reserve(self, *, estimated_usd: float) -> tuple[bool, str]:
        from sqlalchemy import select, text

        if self._corrupt or not math.isfinite(estimated_usd) or estimated_usd < 0:
            return False, "Modal database spend ledger is unavailable or invalid (fail-closed)."

        now = _utcnow()
        day_utc = now.strftime("%Y-%m-%d")
        month_utc = now.strftime("%Y-%m")
        try:
            with self._session_factory() as db:
                is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
                if not is_pg and db.bind is not None and db.bind.dialect.name == "sqlite":
                    db.execute(text("BEGIN IMMEDIATE"))

                stmt = select(self._ledger_tbl).where(self._ledger_tbl.c.provider == self.provider)
                if is_pg:
                    stmt = stmt.with_for_update()
                row = db.execute(stmt).mappings().first()
                if row is None:
                    if is_pg:
                        from sqlalchemy.dialects.postgresql import insert as pg_insert

                        db.execute(
                            pg_insert(self._ledger_tbl)
                            .values(
                                provider=self.provider,
                                day_utc=day_utc,
                                month_utc=month_utc,
                                daily_usd=0.0,
                                monthly_usd=0.0,
                                daily_invocations=0,
                                monthly_invocations=0,
                                updated_at=now,
                            )
                            .on_conflict_do_nothing(index_elements=["provider"])
                        )
                    else:
                        db.execute(
                            self._ledger_tbl.insert().values(
                                provider=self.provider,
                                day_utc=day_utc,
                                month_utc=month_utc,
                                daily_usd=0.0,
                                monthly_usd=0.0,
                                daily_invocations=0,
                                monthly_invocations=0,
                                updated_at=now,
                            )
                        )
                    db.flush()
                    row = db.execute(stmt).mappings().first()
                    assert row is not None

                cur_daily_usd = float(row["daily_usd"]) if row["day_utc"] == day_utc else 0.0
                cur_daily_inv = int(row["daily_invocations"]) if row["day_utc"] == day_utc else 0
                cur_monthly_usd = float(row["monthly_usd"]) if row["month_utc"] == month_utc else 0.0
                cur_monthly_inv = int(row["monthly_invocations"]) if row["month_utc"] == month_utc else 0

                if cur_monthly_usd + estimated_usd > self.max_monthly_usd + 1e-12:
                    db.rollback()
                    return (
                        False,
                        f"Modal monthly execution ceiling reached (${cur_monthly_usd:.4f} / ${self.max_monthly_usd:.4f}).",
                    )

                new_monthly_usd = round(cur_monthly_usd + estimated_usd, 8)
                new_daily_usd = round(cur_daily_usd + estimated_usd, 8)
                db.execute(
                    self._ledger_tbl.update()
                    .where(self._ledger_tbl.c.provider == self.provider)
                    .values(
                        day_utc=day_utc,
                        month_utc=month_utc,
                        daily_usd=new_daily_usd,
                        monthly_usd=new_monthly_usd,
                        daily_invocations=cur_daily_inv + 1,
                        monthly_invocations=cur_monthly_inv + 1,
                        updated_at=now,
                    )
                )
                db.execute(
                    self._res_tbl.insert().values(
                        reservation_id=f"exres_{uuid.uuid4().hex[:16]}",
                        provider=self.provider,
                        day_utc=day_utc,
                        month_utc=month_utc,
                        reserved_usd=estimated_usd,
                        settled_usd=estimated_usd,
                        status="settled",
                        created_at=now,
                        updated_at=now,
                    )
                )
                db.commit()
                return True, "ok"
        except Exception as exc:
            return False, f"Modal database spend reservation failed closed: {exc}"

    def settle(
        self,
        *,
        reserved_usd: float,
        actual_usd: float,
        execution_id: str | None = None,
    ) -> dict[str, Any]:
        """Atomically reconcile actual execution+cleanup cost against reserved USD (idempotent per execution_id)."""
        if execution_id:
            with self._settled_lock:
                if execution_id in self._settled_ids:
                    return {"settled": False, "reason": "duplicate_settlement_ignored"}
                self._settled_ids.add(execution_id)

        from sqlalchemy import select

        now = _utcnow()
        month_utc = now.strftime("%Y-%m")
        delta = round(max(0.0, float(actual_usd)) - max(0.0, float(reserved_usd)), 8)
        if abs(delta) < 1e-9:
            return {"settled": True, "delta_usd": 0.0}
        try:
            with self._session_factory() as db:
                stmt = select(self._ledger_tbl).where(self._ledger_tbl.c.provider == self.provider)
                if self._engine.dialect.name in {"postgresql", "mysql", "oracle", "mssql"}:
                    stmt = stmt.with_for_update()
                row = db.execute(stmt).mappings().first()
                if row is None or row["month_utc"] != month_utc:
                    return {"settled": False, "reason": "ledger_month_changed"}
                new_daily = max(0.0, round(float(row["daily_usd"] or 0.0) + delta, 8))
                new_monthly = max(0.0, round(float(row["monthly_usd"] or 0.0) + delta, 8))
                db.execute(
                    self._ledger_tbl.update()
                    .where(self._ledger_tbl.c.provider == self.provider)
                    .values(daily_usd=new_daily, monthly_usd=new_monthly, updated_at=now)
                )
                db.commit()
                return {"settled": True, "delta_usd": delta, "monthly_usd": new_monthly}
        except Exception as exc:
            _LOG.error("Failed to settle execution spend delta for provider=%s: %s", self.provider, exc)
            return {"settled": False, "reason": str(exc)}

    def record_cleanup_failure(self, *, sandbox_id: str, error_message: str) -> None:
        now = _utcnow()
        try:
            with self._session_factory() as db:
                db.execute(
                    self._cleanup_tbl.insert().values(
                        provider=self.provider,
                        sandbox_id=sandbox_id[:128],
                        error_message=error_message[:1000],
                        attempts=1,
                        resolved=False,
                        created_at=now,
                        updated_at=now,
                    )
                )
                db.commit()
        except Exception as exc:
            _LOG.error("Failed to persist sandbox cleanup failure record: %s", exc)

    def snapshot(self) -> dict[str, Any]:
        from sqlalchemy import select

        now = _utcnow()
        month_utc = now.strftime("%Y-%m")
        if self._corrupt:
            return {"month": month_utc, "spent_usd": 0.0, "invocations": 0, "max_monthly_usd": self.max_monthly_usd, "corrupt": True, "backend": "database"}
        try:
            with self._session_factory() as db:
                row = db.execute(
                    select(self._ledger_tbl).where(self._ledger_tbl.c.provider == self.provider)
                ).mappings().first()
                if row is None or row["month_utc"] != month_utc:
                    spent = 0.0
                    inv = 0
                else:
                    spent = float(row["monthly_usd"])
                    inv = int(row["monthly_invocations"])
                return {
                    "month": month_utc,
                    "spent_usd": spent,
                    "invocations": inv,
                    "max_monthly_usd": self.max_monthly_usd,
                    "corrupt": False,
                    "backend": "database",
                }
        except Exception:
            return {"month": month_utc, "spent_usd": 0.0, "invocations": 0, "max_monthly_usd": self.max_monthly_usd, "corrupt": True, "backend": "database"}


class ModalSpendGuard:
    """Fail-closed monthly pre-admission spending guard for Modal Sandbox invocations (H5).

    Prefers shared transactional `DatabaseModalSpendGuard` whenever `database_url` is provided.
    In local file mode (`state_path`), acquires an exclusive cross-process lock and reloads
    disk state on every reservation so concurrent guards never overwrite each other's spend.
    Fails closed when `require_durable=True` and neither `database_url` nor `state_path` is set.
    """

    def __init__(
        self,
        *,
        max_monthly_usd: float = 4.0,
        state_path: Path | None = None,
        database_url: str | None = None,
        require_durable: bool = False,
    ) -> None:
        self.max_monthly_usd = max(0.0, float(max_monthly_usd))
        self.state_path = state_path
        self.database_url = (database_url or "").strip() or None
        self.require_durable = require_durable
        self._lock = threading.Lock()
        self._month = datetime.now(timezone.utc).strftime("%Y-%m")
        self._spent_usd = 0.0
        self._invocations = 0
        self._corrupt = False
        self._db_guard: DatabaseModalSpendGuard | None = None

        if self.database_url:
            self._db_guard = DatabaseModalSpendGuard(
                database_url=self.database_url,
                max_monthly_usd=self.max_monthly_usd,
            )
            self._corrupt = self._db_guard._corrupt
        elif self.state_path is None and self.require_durable:
            self._corrupt = True
        else:
            self._load()

    def _acquire_file_lock(self):
        """Acquire a cross-process lockfile next to `state_path`."""
        assert self.state_path is not None
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.state_path.with_suffix(self.state_path.suffix + ".lock")
        fh = open(lock_path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except Exception:
            fh.close()
            raise
        return fh

    @staticmethod
    def _release_file_lock(fh) -> None:
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    def _load(self) -> None:
        if not self.state_path or not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            self._month = str(data["month"])
            self._spent_usd = float(data["spent_usd"])
            self._invocations = int(data["invocations"])
            if self._spent_usd < 0 or self._invocations < 0 or not math.isfinite(self._spent_usd):
                raise ValueError("Invalid modal spend ledger values")
        except Exception:
            self._corrupt = True

    def _save(self) -> bool:
        if not self.state_path:
            return True
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "month": self._month,
                        "spent_usd": round(self._spent_usd, 8),
                        "invocations": self._invocations,
                    }
                ),
                encoding="utf-8",
            )
            tmp.replace(self.state_path)
            return True
        except Exception:
            self._corrupt = True
            return False

    def reserve(self, *, estimated_usd: float) -> tuple[bool, str]:
        if self._db_guard is not None:
            return self._db_guard.reserve(estimated_usd=estimated_usd)

        with self._lock:
            if self._corrupt:
                return False, "Modal spend ledger is unconfigured, corrupt, or unwritable (fail-closed)."
            lock_fh = self._acquire_file_lock() if self.state_path else None
            try:
                if self.state_path:
                    # Always reload fresh state under lock to prevent multi-instance overwrites (H5)
                    self._load()
                    if self._corrupt:
                        return False, "Modal spend ledger is corrupt (fail-closed)."
                cur_month = datetime.now(timezone.utc).strftime("%Y-%m")
                if cur_month != self._month:
                    self._month = cur_month
                    self._spent_usd = 0.0
                    self._invocations = 0
                if self._spent_usd + estimated_usd > self.max_monthly_usd + 1e-12:
                    return (
                        False,
                        f"Modal monthly execution ceiling reached (${self._spent_usd:.4f} / ${self.max_monthly_usd:.4f}).",
                    )
                self._spent_usd = round(self._spent_usd + estimated_usd, 8)
                self._invocations += 1
                if not self._save():
                    return False, "Failed to persist Modal spend reservation (fail-closed)."
                return True, "ok"
            finally:
                if lock_fh is not None:
                    self._release_file_lock(lock_fh)

    def settle(
        self,
        *,
        reserved_usd: float,
        actual_usd: float,
        execution_id: str | None = None,
    ) -> dict[str, Any]:
        """Reconcile actual execution+cleanup cost against reserved USD (idempotent per execution_id)."""
        if self._db_guard is not None:
            return self._db_guard.settle(
                reserved_usd=reserved_usd,
                actual_usd=actual_usd,
                execution_id=execution_id,
            )
        with self._lock:
            if not hasattr(self, "_settled_ids"):
                self._settled_ids: set[str] = set()
            if execution_id:
                if execution_id in self._settled_ids:
                    return {"settled": False, "reason": "duplicate_settlement_ignored"}
                self._settled_ids.add(execution_id)
            delta = round(max(0.0, float(actual_usd)) - max(0.0, float(reserved_usd)), 8)
            self._spent_usd = max(0.0, round(self._spent_usd + delta, 8))
            if self.state_path is not None and not self._corrupt:
                self._save()
            return {"settled": True, "delta_usd": delta, "monthly_usd": self._spent_usd}

    def record_cleanup_failure(self, *, sandbox_id: str, error_message: str) -> None:
        if self._db_guard is not None:
            self._db_guard.record_cleanup_failure(sandbox_id=sandbox_id, error_message=error_message)

    def snapshot(self) -> dict[str, Any]:
        if self._db_guard is not None:
            return self._db_guard.snapshot()
        with self._lock:
            if self.state_path and self.state_path.exists() and not self._corrupt:
                self._load()
            return {
                "month": self._month,
                "spent_usd": self._spent_usd,
                "invocations": self._invocations,
                "max_monthly_usd": self.max_monthly_usd,
                "corrupt": self._corrupt,
                "backend": "file" if self.state_path else "memory",
            }


class ModalSandboxRunner:
    """Optional Modal Sandboxes runner (gVisor + `block_network=True`, fail-closed without creds/digest/budget)."""

    provider_name = "modal"

    def __init__(
        self,
        *,
        image_ref: str | None = None,
        token_id: str | None = None,
        token_secret: str | None = None,
        app_name: str | None = None,
        require_digest: bool | None = None,
        spend_guard: ModalSpendGuard | DatabaseModalSpendGuard | None = None,
        sandbox_factory: Callable[..., Any] | None = None,
        cleanup_timeout_seconds: float = 5.0,
        startup_timeout_seconds: float = 0.0,
        remote_io_overhead_seconds: float = 0.0,
    ) -> None:
        self.image_ref = (
            image_ref
            or os.environ.get("CODEDNA_MODAL_SANDBOX_IMAGE")
            or os.environ.get("CODEDNA_SANDBOX_IMAGE", "")
        ).strip()
        self._token_id = (token_id if token_id is not None else os.environ.get("MODAL_TOKEN_ID", "")).strip()
        self._token_secret = (
            token_secret if token_secret is not None else os.environ.get("MODAL_TOKEN_SECRET", "")
        ).strip()
        self.app_name = (app_name or os.environ.get("CODEDNA_MODAL_APP_NAME", "codedna-sandbox")).strip()

        is_prod = os.environ.get("CODEDNA_ENV", "").strip().lower() == "production" or (
            os.environ.get("PAYG_MODE", "").strip().lower() in {"1", "true", "yes"}
        )
        if require_digest is None:
            env_req = os.environ.get("CODEDNA_MODAL_REQUIRE_DIGEST", "").strip().lower()
            self.require_digest = (env_req in {"1", "true", "yes"}) if env_req else is_prod
        else:
            self.require_digest = require_digest

        if spend_guard is not None:
            self.spend_guard = spend_guard
        else:
            db_url = os.environ.get("CODEDNA_MODAL_SPEND_DATABASE_URL", "").strip()
            ledger_path_raw = os.environ.get("CODEDNA_MODAL_SPEND_LEDGER_PATH", "").strip()
            max_usd = float(os.environ.get("CODEDNA_MODAL_MAX_MONTHLY_USD", "4.0"))
            self.spend_guard = ModalSpendGuard(
                max_monthly_usd=max_usd,
                state_path=Path(ledger_path_raw) if ledger_path_raw else None,
                database_url=db_url or None,
                require_durable=is_prod,
            )

        self._sandbox_factory = sandbox_factory
        self._cleanup_timeout_seconds = max(0.1, float(cleanup_timeout_seconds))
        self.startup_timeout_seconds = max(0.0, min(MODAL_STARTUP_DEADLINE_SECONDS, float(startup_timeout_seconds)))
        self.remote_io_overhead_seconds = max(
            0.0, min(MODAL_REMOTE_IO_OVERHEAD_SECONDS, float(remote_io_overhead_seconds))
        )
        self.invocation_count = 0
        self.cleanup_failures = 0
        self.last_cleanup_error: str | None = None
        self.pending_cleanup_records: list[dict[str, Any]] = []
        self.last_phase_timings: dict[str, float] = {}
        self._handle_lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self._cached_app: Any = None
        self._cached_image: Any = None

    def _has_credentials(self) -> bool:
        return bool(self._token_id and self._token_secret)

    def _image_valid(self) -> bool:
        if not self.image_ref:
            return False
        if self.require_digest and not _DIGEST_REF_RE.fullmatch(self.image_ref):
            return False
        return True

    def _sdk_installed(self) -> bool:
        if self._sandbox_factory is not None:
            return True
        try:
            import modal  # noqa: F401
            return True
        except (ImportError, RuntimeError):
            return False

    def available(self) -> bool:
        return (
            self._has_credentials()
            and self._image_valid()
            and self._sdk_installed()
            and not self.spend_guard.snapshot()["corrupt"]
        )

    def identity(self) -> str:
        if not self.available():
            return "modal-unavailable"
        return f"modal-gvisor:{self.image_ref}"

    def compile(self, source: str, timeout: float, *,
                workflow_deadline: float | None = None) -> tuple[bytes | None, ExecutionResult]:
        try:
            payload = source.encode("utf-8")
        except UnicodeEncodeError:
            return None, ExecutionResult(status="compile_error", stderr="Source must be valid UTF-8.")
        if len(payload) > SOURCE_LIMIT:
            return None, ExecutionResult(status="compile_error", stderr="Source exceeds byte limit.")
        artifact, result = self._sandbox("compile", payload, timeout, workflow_deadline=workflow_deadline)
        return (artifact if result.status == "ok" else None), result

    def run(self, artifact: bytes, stdin: str, timeout: float, *,
            workflow_deadline: float | None = None) -> ExecutionResult:
        input_bytes = stdin.encode("utf-8")
        if not 0 < len(artifact) <= ARTIFACT_LIMIT or len(input_bytes) > MAX_STDIN_BYTES:
            return _infra_error("Isolated execution input exceeds protocol limits.")
        payload = struct.pack("!I", len(artifact)) + artifact + input_bytes
        _, result = self._sandbox("run", payload, timeout, workflow_deadline=workflow_deadline)
        return result

    def compile_and_run_batch(
        self,
        source: str,
        cases: list[Any],
        compile_timeout: float,
        run_timeout: float,
        *,
        workflow_deadline: float | None = None,
    ) -> Any:
        """Compile C++17 source ONCE and execute all testcases in fresh child processes inside ONE Modal sandbox.

        Preserves 100% isolation:
          - Reference and Candidate ALWAYS run in separate Modal gVisor sandboxes.
          - `block_network=True`, `env={}`, hard `(1.0, 1.0)` CPU & `(512, 512)` MiB memory.
          - Each testcase runs in a fresh `subprocess.Popen` of the trusted launcher with independent RLIMITs & SIGKILL.
        """
        from .batch_protocol import (
            BatchExecutionOutcome,
            decode_compile_and_run_envelope,
            encode_compile_and_run_payload,
        )

        if not self._has_credentials():
            return BatchExecutionOutcome(
                compile_result=_infra_error("Modal sandbox credentials (MODAL_TOKEN_ID / MODAL_TOKEN_SECRET) are not configured."),
            )
        if not self._image_valid():
            return BatchExecutionOutcome(
                compile_result=_infra_error(
                    "Modal sandbox requires a valid immutable digest-pinned image reference (@sha256:...) in production."
                ),
            )
        if not self._sdk_installed():
            return BatchExecutionOutcome(compile_result=_infra_error("Modal Python SDK is not installed."))

        payload, encode_err = encode_compile_and_run_payload(source, cases)
        if encode_err or payload is None:
            return BatchExecutionOutcome(
                compile_result=ExecutionResult(status="compile_error", stderr=encode_err or "Invalid batch input."),
            )
        if not math.isfinite(compile_timeout) or compile_timeout <= 0 or not math.isfinite(run_timeout) or run_timeout <= 0:
            return BatchExecutionOutcome(compile_result=ExecutionResult(status="timeout"))

        started = time.monotonic()
        bounded_compile = max(1.0, min(60.0, float(compile_timeout)))
        bounded_run = max(0.1, min(60.0, float(run_timeout)))
        batch_budget = min(90.0, bounded_run * len(cases) + 2.0)
        remote_io_budget = self.remote_io_overhead_seconds
        total_budget = bounded_compile + batch_budget + self.startup_timeout_seconds + remote_io_budget
        deadline = started + total_budget
        if workflow_deadline is not None:
            deadline = min(deadline, workflow_deadline)
        startup_deadline = min(deadline, started + self.startup_timeout_seconds) if self.startup_timeout_seconds else deadline
        memory_mib = 512

        billable_seconds = math.ceil(bounded_compile + batch_budget) + self.startup_timeout_seconds + remote_io_budget
        est_usd = (
            billable_seconds * MODAL_CPU_HARD_TUPLE[1] * MODAL_SB_CPU_USD_PER_SEC
            + billable_seconds * (memory_mib / 1024.0) * MODAL_SB_MEM_USD_PER_GIB_SEC
        )
        allowed, reason = self.spend_guard.reserve(estimated_usd=est_usd)
        if not allowed:
            return BatchExecutionOutcome(compile_result=_infra_error(f"Modal execution budget blocked: {reason}"))

        batch_stdout_limit = len(cases) * (OUTPUT_LIMIT * 3 + 2048) + 8192
        stderr_limit = OUTPUT_LIMIT + len(START_MARKER)
        sb = None
        timings: dict[str, float] = {}
        try:
            sb = _run_with_deadline(
                lambda: self._create_modal_sandbox(
                    operation="compile_and_run_batch",
                    memory_mib=memory_mib,
                    timeout_seconds=math.ceil(total_budget),
                    exec_timeout_seconds=bounded_compile,
                    batch_budget_seconds=batch_budget,
                ),
                startup_deadline,
                "create",
                on_late_result=self._cleanup_sandbox,
            )
            with self._stats_lock:
                self.invocation_count += 1
            timings["startup_s"] = round(time.monotonic() - started, 4)
            execution_deadline = min(deadline, time.monotonic() + bounded_compile + batch_budget + remote_io_budget)

            t_stdin = time.monotonic()
            stdin_stream = getattr(sb, "stdin", None)
            if stdin_stream is not None:
                def _write_stdin() -> None:
                    stdin_stream.write(payload)
                    if hasattr(stdin_stream, "write_eof"):
                        stdin_stream.write_eof()
                    if hasattr(stdin_stream, "drain"):
                        stdin_stream.drain()

                _run_with_deadline(_write_stdin, execution_deadline, "stdin")
            timings["stdin_s"] = round(time.monotonic() - t_stdin, 4)

            t_wait = time.monotonic()
            _run_with_deadline(lambda: sb.wait(), execution_deadline, "wait")
            timings["wait_s"] = round(time.monotonic() - t_wait, 4)

            t_read = time.monotonic()
            returncode = getattr(sb, "returncode", None)
            wire = self._sandbox_factory is None
            wire_stdout_limit = 4 * ((batch_stdout_limit + 3) // 3) if wire else batch_stdout_limit
            wire_stderr_limit = 4 * ((stderr_limit + 3) // 3) if wire else stderr_limit
            raw_stdout, out_overflow = _run_with_deadline(
                lambda: _read_bounded_stream(getattr(sb, "stdout", None), wire_stdout_limit),
                execution_deadline,
                "stdout_read",
            )
            raw_stderr, err_overflow = _run_with_deadline(
                lambda: _read_bounded_stream(getattr(sb, "stderr", None), wire_stderr_limit),
                execution_deadline,
                "stderr_read",
            )
            timings["read_s"] = round(time.monotonic() - t_read, 4)
            timings["total_s"] = round(time.monotonic() - started, 4)

            if wire:
                if out_overflow or err_overflow:
                    return BatchExecutionOutcome(
                        compile_result=_infra_error("Modal batch sandbox exceeded wire envelope output limit."),
                        timings=timings,
                    )
                try:
                    raw_stdout = base64.b64decode(raw_stdout, validate=True)
                    raw_stderr = base64.b64decode(raw_stderr, validate=True)
                except ValueError:
                    return BatchExecutionOutcome(
                        compile_result=_infra_error("Modal batch sandbox returned an invalid ASCII wire envelope."),
                        timings=timings,
                    )

            if not raw_stderr.startswith(START_MARKER):
                return BatchExecutionOutcome(
                    compile_result=_infra_error("Modal batch sandbox did not confirm startup."),
                    timings=timings,
                )
            if returncode == 124:
                return BatchExecutionOutcome(
                    compile_result=ExecutionResult(
                        status="timeout",
                        stderr="Modal batch sandbox exceeded wall-clock deadline.",
                        duration_ms=round((time.monotonic() - started) * 1000),
                    ),
                    timings=timings,
                )
            if returncode != 0:
                return BatchExecutionOutcome(
                    compile_result=_infra_error(f"Modal batch supervisor exited with code {returncode}."),
                    timings=timings,
                )

            outcome = decode_compile_and_run_envelope(raw_stdout, len(cases))
            merged_timings = {**outcome.timings, **timings}
            outcome.timings = merged_timings
            with self._stats_lock:
                self.last_phase_timings = dict(merged_timings)
            return outcome
        except (_OperationDeadlineExceeded, TimeoutError) as exc:
            return BatchExecutionOutcome(
                compile_result=ExecutionResult(
                    status="timeout",
                    stderr=str(exc) or "Modal batch sandbox exceeded wall-clock deadline.",
                    duration_ms=round((time.monotonic() - started) * 1000),
                ),
                timings=timings,
            )
        except UnsupportedStreamError as exc:
            return BatchExecutionOutcome(
                compile_result=_infra_error(f"Modal sandbox stream safety violation: {exc}"),
                timings=timings,
            )
        except Exception as exc:
            _LOG.warning("Modal batch sandbox execution error: %s", exc)
            return BatchExecutionOutcome(
                compile_result=_infra_error(f"Modal sandbox control error: {exc}"),
                timings=timings,
            )
        finally:
            if sb is not None:
                self._cleanup_sandbox(sb)

    def _get_modal_handles(self) -> tuple[Any, Any]:
        with self._handle_lock:
            if self._cached_app is not None and self._cached_image is not None:
                return self._cached_app, self._cached_image
            import modal

            lookup_started = time.monotonic()
            app = modal.App.lookup(self.app_name, create_if_missing=False)
            _LOG.info("Modal app lookup completed in %.3fs (cached for runner)", time.monotonic() - lookup_started)
            image_started = time.monotonic()
            image = modal.Image.from_registry(self.image_ref).entrypoint(["/usr/bin/env"])
            _LOG.info("Modal image handle prepared in %.3fs (cached for runner)", time.monotonic() - image_started)
            self._cached_app = app
            self._cached_image = image
            return app, image

    def _create_modal_sandbox(
        self,
        *,
        operation: str,
        memory_mib: int,
        timeout_seconds: int,
        exec_timeout_seconds: float | None = None,
        batch_budget_seconds: float | None = None,
    ) -> Any:
        # H6: Pass explicit hard (request, limit) tuples — never scalar requests that can burst
        cpu_hard = MODAL_CPU_HARD_TUPLE
        memory_hard = (memory_mib, memory_mib)
        effective_exec_timeout = float(timeout_seconds) if exec_timeout_seconds is None else float(exec_timeout_seconds)
        spec = {
            "command": ["/usr/bin/python3", "-I", "/usr/local/lib/codedna-sandbox.py", operation],
            "operation": operation,
            "image_ref": self.image_ref,
            "app_name": self.app_name,
            "cpu": cpu_hard,
            "memory_mib": memory_hard,
            "timeout_seconds": timeout_seconds,
            "exec_timeout_seconds": effective_exec_timeout,
            "block_network": True,
            "env": {},
        }
        if batch_budget_seconds is not None:
            spec["batch_budget_seconds"] = float(batch_budget_seconds)
        if self._sandbox_factory is not None:
            return self._sandbox_factory(**spec)

        import modal

        app, image = self._get_modal_handles()
        create_started = time.monotonic()
        io_limit = max(5.0, self.remote_io_overhead_seconds) if self.remote_io_overhead_seconds > 0 else 15.0
        if operation == "compile_and_run_batch":
            effective_batch_budget = float(batch_budget_seconds if batch_budget_seconds is not None else timeout_seconds)
            sandbox = modal.Sandbox.create(
                "/usr/bin/python3",
                "-I",
                "-c",
                WIRE_COMPILE_AND_RUN_BATCH_WRAPPER,
                "/usr/local/lib/codedna-sandbox.py",
                f"{effective_exec_timeout:.3f}",
                f"{io_limit:.3f}",
                f"{effective_batch_budget:.3f}",
                "--wire-b64",
                app=app,
                image=image,
                cpu=cpu_hard,
                memory=memory_hard,
                timeout=spec["timeout_seconds"],
                block_network=True,
                env={},
            )
        else:
            sandbox = modal.Sandbox.create(
                "/usr/bin/python3",
                "-I",
                "-c",
                WIRE_WRAPPER,
                operation,
                "/usr/local/lib/codedna-sandbox.py",
                f"{effective_exec_timeout:.3f}",
                f"{io_limit:.3f}",
                app=app,
                image=image,
                cpu=cpu_hard,
                memory=memory_hard,
                timeout=spec["timeout_seconds"],
                block_network=True,
                env={},
            )
        _LOG.info("Modal Sandbox.create(%s) returned in %.3fs", operation, time.monotonic() - create_started)
        return sandbox

    def _record_cleanup_failure(self, sb: Any, exc: BaseException) -> None:
        with self._stats_lock:
            self.cleanup_failures += 1
            err_msg = str(exc)[:300]
            self.last_cleanup_error = err_msg
            sandbox_id = str(getattr(sb, "object_id", None) or getattr(sb, "id", None) or f"unknown-{self.invocation_count}")
            record = {
                "provider": "modal",
                "sandbox_id": sandbox_id,
                "error_message": err_msg,
                "recorded_at": _utcnow().isoformat(),
            }
            self.pending_cleanup_records.append(record)
            failures_count = self.cleanup_failures
        if hasattr(self.spend_guard, "record_cleanup_failure"):
            self.spend_guard.record_cleanup_failure(sandbox_id=sandbox_id, error_message=err_msg)
        _LOG.error(
            "CRITICAL: Failed to terminate Modal sandbox %s (cleanup_failures=%d): %s",
            sandbox_id,
            failures_count,
            exc,
        )

    def _sandbox(self, operation: str, payload: bytes, timeout: float, *,
                 workflow_deadline: float | None = None) -> tuple[bytes, ExecutionResult]:
        if not self._has_credentials():
            return b"", _infra_error("Modal sandbox credentials (MODAL_TOKEN_ID / MODAL_TOKEN_SECRET) are not configured.")
        if not self._image_valid():
            return b"", _infra_error(
                "Modal sandbox requires a valid immutable digest-pinned image reference (@sha256:...) in production."
            )
        if not self._sdk_installed():
            return b"", _infra_error("Modal Python SDK is not installed.")
        if not math.isfinite(timeout) or timeout <= 0:
            return b"", ExecutionResult(status="timeout")

        started = time.monotonic()
        bounded_timeout = max(1, min(60, math.ceil(timeout)))
        # Honor fractional test deadlines as well as integer production ceilings
        effective_budget = min(float(bounded_timeout), float(timeout))
        remote_io_budget = self.remote_io_overhead_seconds
        total_budget = effective_budget + self.startup_timeout_seconds + remote_io_budget
        deadline = started + total_budget
        if workflow_deadline is not None:
            deadline = min(deadline, workflow_deadline)
        startup_deadline = min(deadline, started + self.startup_timeout_seconds) if self.startup_timeout_seconds else deadline
        compiling = operation == "compile"
        memory_mib = 512 if compiling else 128

        # Pre-admission spending reservation (conservative upper bound including startup & remote-I/O overhead)
        billable_seconds = bounded_timeout + self.startup_timeout_seconds + remote_io_budget
        est_usd = (
            billable_seconds * MODAL_CPU_HARD_TUPLE[1] * MODAL_SB_CPU_USD_PER_SEC
            + billable_seconds * (memory_mib / 1024.0) * MODAL_SB_MEM_USD_PER_GIB_SEC
        )
        allowed, reason = self.spend_guard.reserve(estimated_usd=est_usd)
        if not allowed:
            return b"", _infra_error(f"Modal execution budget blocked: {reason}")

        stdout_limit = ARTIFACT_LIMIT if compiling else OUTPUT_LIMIT
        stderr_limit = OUTPUT_LIMIT + len(START_MARKER)

        sb = None
        timings: dict[str, float] = {}
        try:
            # Provider startup has its own cap; all phases remain strictly under workflow_deadline.
            sb = _run_with_deadline(
                lambda: self._create_modal_sandbox(
                    operation=operation,
                    memory_mib=memory_mib,
                    timeout_seconds=math.ceil(total_budget),
                    exec_timeout_seconds=effective_budget,
                ),
                startup_deadline,
                "create",
                on_late_result=self._cleanup_sandbox,
            )
            with self._stats_lock:
                self.invocation_count += 1
            timings["startup_s"] = round(time.monotonic() - started, 3)
            # Host-side execution deadline includes bounded remote-I/O overhead while the
            # internal WIRE_WRAPPER enforces `effective_budget` independently on the child process.
            execution_deadline = min(deadline, time.monotonic() + effective_budget + remote_io_budget)

            t_stdin = time.monotonic()
            stdin_stream = getattr(sb, "stdin", None)
            if stdin_stream is not None:
                def _write_stdin() -> None:
                    stdin_stream.write(payload)
                    if hasattr(stdin_stream, "write_eof"):
                        stdin_stream.write_eof()
                    if hasattr(stdin_stream, "drain"):
                        stdin_stream.drain()

                _run_with_deadline(_write_stdin, execution_deadline, "stdin")
            timings["stdin_s"] = round(time.monotonic() - t_stdin, 3)

            t_wait = time.monotonic()
            _run_with_deadline(lambda: sb.wait(), execution_deadline, "wait")
            timings["wait_s"] = round(time.monotonic() - t_wait, 3)

            t_read = time.monotonic()
            returncode = getattr(sb, "returncode", None)
            wire = self._sandbox_factory is None
            wire_stdout_limit = 4 * ((stdout_limit + 3) // 3) if wire else stdout_limit
            wire_stderr_limit = 4 * ((stderr_limit + 3) // 3) if wire else stderr_limit
            raw_stdout, out_overflow = _run_with_deadline(
                lambda: _read_bounded_stream(getattr(sb, "stdout", None), wire_stdout_limit),
                execution_deadline,
                "stdout_read",
            )
            raw_stderr, err_overflow = _run_with_deadline(
                lambda: _read_bounded_stream(getattr(sb, "stderr", None), wire_stderr_limit),
                execution_deadline,
                "stderr_read",
            )
            timings["read_s"] = round(time.monotonic() - t_read, 3)
            timings["total_s"] = round(time.monotonic() - started, 3)
            with self._stats_lock:
                self.last_phase_timings = dict(timings)
            _LOG.info(
                "Modal %s timings: startup=%.3fs stdin=%.3fs wait=%.3fs read=%.3fs total=%.3fs (exec_limit=%.2fs io_overhead=%.2fs)",
                operation,
                timings["startup_s"],
                timings["stdin_s"],
                timings["wait_s"],
                timings["read_s"],
                timings["total_s"],
                effective_budget,
                remote_io_budget,
            )

            if wire:
                if out_overflow or err_overflow:
                    return b"", ExecutionResult(status="output_limit")
                try:
                    raw_stdout = base64.b64decode(raw_stdout, validate=True)
                    raw_stderr = base64.b64decode(raw_stderr, validate=True)
                except ValueError:
                    return b"", _infra_error("Modal sandbox returned an invalid ASCII wire envelope.")
                out_overflow = len(raw_stdout) > stdout_limit
                err_overflow = len(raw_stderr) > stderr_limit
                raw_stdout = raw_stdout[:stdout_limit]
                raw_stderr = raw_stderr[:stderr_limit]

            if not raw_stderr.startswith(START_MARKER):
                return b"", _infra_error("Modal sandbox did not confirm that the isolated program started.")

            status: str | None = None
            if out_overflow or err_overflow:
                status = "output_limit"
            elif returncode is None:
                return b"", _infra_error("Modal sandbox ended without a verified exit code.")
            elif returncode == 137:
                status = "memory_limit"
            elif returncode == 124:
                status = "timeout"
            elif returncode == 125:
                return b"", _infra_error("Sandbox launcher failed while supervising the isolated program.")
            elif returncode == 0:
                if compiling and not raw_stdout.startswith(b"\x7fELF"):
                    return b"", _infra_error("Modal sandbox compiler did not produce an ELF executable artifact.")
                status = "ok"
            elif not compiling:
                status = "runtime_error"
            elif returncode == 1:
                status = "compile_error"
            elif returncode == 2:
                status = "output_limit"
            else:
                return b"", _infra_error("Modal sandbox compiler initialization failed.")

            stderr_text = raw_stderr[len(START_MARKER):].decode("utf-8", errors="replace")
            stdout_text = ""
            if not compiling:
                try:
                    stdout_text = raw_stdout.decode("utf-8")
                except UnicodeDecodeError:
                    stdout_text = raw_stdout.decode("utf-8", errors="replace")
                    if status == "ok":
                        status = "runtime_error"
                        stderr_text = "Program stdout was not valid UTF-8.\n" + stderr_text

            return raw_stdout, ExecutionResult(
                status=status,
                stdout=stdout_text,
                stderr=stderr_text,
                duration_ms=round((time.monotonic() - started) * 1000),
                exit_code=returncode,
            )
        except (_OperationDeadlineExceeded, TimeoutError) as exc:
            return b"", ExecutionResult(
                status="timeout",
                stderr=str(exc) or "Modal sandbox exceeded wall-clock deadline.",
                duration_ms=round((time.monotonic() - started) * 1000),
            )
        except UnsupportedStreamError as exc:
            return b"", _infra_error(f"Modal sandbox stream safety violation: {exc}")
        except Exception as exc:
            _LOG.warning("Modal sandbox execution error: %s", exc)
            return b"", _infra_error(f"Modal sandbox control error: {exc}")
        finally:
            if sb is not None:
                self._cleanup_sandbox(sb)

    def _cleanup_sandbox(self, sb: Any) -> None:
        cleanup_deadline = time.monotonic() + self._cleanup_timeout_seconds
        try:
            _run_with_deadline(lambda: sb.terminate(), cleanup_deadline, "terminate")
        except BaseException as cleanup_exc:
            self._record_cleanup_failure(sb, cleanup_exc)
