"""Database engine, session factory, initialization, and fixture seeding."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Callable, Generator, TypeVar

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from database.models import Base, Problem, Profile

T = TypeVar("T")
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "database" / "codedna.db"
FIXTURES_PATH = REPO_ROOT / "fixtures" / "problems.json"

DEFAULT_PROFILE_ID = "local-programmer"


def _resolve_db_url(db_url: str | None = None, *, prefer_direct: bool = False) -> str:
    if db_url:
        return db_url
    if prefer_direct:
        direct = os.getenv("DIRECT_DATABASE_URL", "").strip()
        if direct:
            return direct
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        return url
    DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"


def _is_remote_postgres(url: str) -> bool:
    low = url.lower()
    if not (low.startswith("postgresql") or low.startswith("postgres://")):
        return False
    return not any(h in low for h in ("localhost", "127.0.0.1", "@postgres:", "@db:"))


def create_db_engine(db_url: str | None = None, *, prefer_direct: bool = False):
    resolved = _resolve_db_url(db_url, prefer_direct=prefer_direct)
    is_sqlite = resolved.startswith("sqlite")
    is_postgres = resolved.lower().startswith(("postgresql", "postgres://"))
    if resolved.startswith("sqlite:///"):
        raw_path = resolved.replace("sqlite:///", "", 1)
        if raw_path and raw_path != ":memory:":
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)

    connect_args: dict = {"check_same_thread": False} if is_sqlite else {}
    if is_postgres:
        sslmode = os.getenv("DB_SSLMODE", "").strip()
        if not sslmode and _is_remote_postgres(resolved) and "sslmode=" not in resolved.lower():
            sslmode = "require"
        if sslmode and "sslmode=" not in resolved.lower():
            connect_args["sslmode"] = sslmode
        connect_timeout = int(os.getenv("DB_CONNECT_TIMEOUT_SECONDS", "10"))
        if "connect_timeout=" not in resolved.lower():
            connect_args["connect_timeout"] = connect_timeout

    engine_kwargs: dict = {"connect_args": connect_args, "future": True, "pool_pre_ping": True}

    # Serverless databases (Neon pooled endpoint / Azure SQL Serverless) benefit from NullPool
    # so idle connections do not block scale-to-zero or exhaust PgBouncer session slots.
    use_null_pool = os.getenv("DB_USE_NULL_POOL", "false").strip().lower() in {"1", "true", "yes"}
    if use_null_pool and not is_sqlite:
        engine_kwargs["poolclass"] = NullPool
    elif not is_sqlite:
        engine_kwargs["pool_size"] = int(os.getenv("DB_POOL_SIZE", "3"))
        engine_kwargs["max_overflow"] = int(os.getenv("DB_MAX_OVERFLOW", "2"))
        engine_kwargs["pool_recycle"] = int(os.getenv("DB_POOL_RECYCLE_SECONDS", "240"))
        engine_kwargs["pool_timeout"] = int(os.getenv("DB_POOL_TIMEOUT_SECONDS", "15"))

    engine = create_engine(resolved, **engine_kwargs)

    if resolved.startswith("sqlite"):
        is_memory = ":memory:" in resolved

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

    return engine


def run_with_db_retry(
    fn: Callable[[], T],
    *,
    max_attempts: int = 3,
    base_delay_seconds: float = 0.25,
) -> T:
    """Retry transient DB OperationalErrors (e.g. Neon scale-to-zero wake-up)."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except OperationalError:
            if attempt >= max_attempts:
                raise
            time.sleep(base_delay_seconds * (2 ** (attempt - 1)))


engine = create_db_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


def _ensure_non_destructive_columns(eng) -> None:
    """Add new nullable/defaulted columns to existing SQLite tables without data loss."""
    inspector = inspect(eng)
    if "mutation_reports" in inspector.get_table_names():
        existing_cols = {col["name"] for col in inspector.get_columns("mutation_reports")}
        additions = [
            ("inconclusive_mutants", "INTEGER NOT NULL DEFAULT 0"),
            ("complete", "BOOLEAN NOT NULL DEFAULT 1"),
            ("mutation_detection_rate_available", "BOOLEAN NOT NULL DEFAULT 1"),
        ]
        with eng.begin() as conn:
            for col_name, col_ddl in additions:
                if col_name not in existing_cols:
                    conn.execute(text(f"ALTER TABLE mutation_reports ADD COLUMN {col_name} {col_ddl}"))


def init_schema(target_engine=None) -> None:
    """Create schema tables and apply non-destructive column additions without seeding."""
    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    _ensure_non_destructive_columns(eng)


def init_db(target_engine=None, *, seed: bool = True) -> None:
    """Initialize schema and optionally seed curated benchmark fixtures."""
    eng = target_engine or engine
    init_schema(eng)
    if seed:
        with sessionmaker(bind=eng, future=True)() as db:
            seed_defaults(db)


CURATED_FIXTURE_VERSION = "2026.12.r2"


def seed_defaults(db: Session) -> None:
    profile = db.get(Profile, DEFAULT_PROFILE_ID)
    if not profile:
        db.add(
            Profile(
                profile_id=DEFAULT_PROFILE_ID,
                display_name="Local Programmer",
                preferences={
                    "ai_analysis_enabled": True,
                    "mistake_prioritization_enabled": True,
                    "minimization_enabled": True,
                    "default_test_count": 30,
                },
            )
        )

    if FIXTURES_PATH.exists():
        problems_data = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
        for item in problems_data:
            existing = db.get(Problem, item["problem_id"])
            if not existing:
                db.add(
                    Problem(
                        problem_id=item["problem_id"],
                        title=item["title"],
                        difficulty=item.get("difficulty", "Medium"),
                        category=item.get("category", "unclassified_failure"),
                        statement=item["statement"],
                        input_format=item["input_format"],
                        output_format=item["output_format"],
                        constraints=item.get("constraints", []),
                        formal_schema=item.get("formal_schema", {}),
                        sample_cases=item.get("sample_cases", []),
                        default_strategies=item.get("default_strategies", []),
                        hints=item.get("hints", []),
                        reference_solution=item["reference_solution"],
                        flawed_candidate=item.get("flawed_candidate", ""),
                        known_counterexamples=item.get("known_counterexamples", []),
                        extra_mutants=item.get("extra_mutants", []),
                        supported_languages=["cpp17"],
                        is_curated=True,
                    )
                )
            elif existing.is_curated:
                # Versioned curated fixture synchronization (preserves all user-created problems & user data)
                existing.title = item["title"]
                existing.statement = item["statement"]
                existing.input_format = item["input_format"]
                existing.output_format = item["output_format"]
                existing.constraints = item.get("constraints", existing.constraints)
                existing.formal_schema = item.get("formal_schema", existing.formal_schema)
                existing.sample_cases = item.get("sample_cases", existing.sample_cases)
                existing.default_strategies = item.get("default_strategies", existing.default_strategies)
                existing.hints = item.get("hints", existing.hints)
                existing.reference_solution = item["reference_solution"]
                existing.flawed_candidate = item.get("flawed_candidate", existing.flawed_candidate)
                existing.known_counterexamples = item.get("known_counterexamples", existing.known_counterexamples)
                existing.extra_mutants = item.get("extra_mutants", existing.extra_mutants)
    db.commit()


def probe_session_connection(
    session_factory: sessionmaker,
    *,
    max_attempts: int = 3,
    base_delay_seconds: float = 0.25,
) -> Session:
    """Open a fresh Session and verify connectivity (e.g. Neon scale-to-zero wake-up) (M2).

    On transient `OperationalError`, invalidates and closes the failed Session before opening
    a brand-new Session on the next attempt (preventing `PendingRollbackError`). Never replays
    arbitrary application writes — only the pre-yield read-only `SELECT 1` probe.
    """
    attempt = 0
    while True:
        attempt += 1
        db = session_factory()
        try:
            db.execute(text("SELECT 1"))
            db.rollback()
            return db
        except OperationalError:
            try:
                db.invalidate()
            except Exception:
                pass
            try:
                db.close()
            except Exception:
                pass
            if attempt >= max_attempts:
                raise
            time.sleep(base_delay_seconds * (2 ** (attempt - 1)))


def get_db() -> Generator[Session, None, None]:
    if engine.dialect.name == "postgresql":
        db = probe_session_connection(SessionLocal)
    else:
        db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
