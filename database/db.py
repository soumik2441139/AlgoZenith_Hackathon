"""Database engine, session factory, initialization, and fixture seeding."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from database.models import Base, Problem, Profile

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "database" / "codedna.db"
FIXTURES_PATH = REPO_ROOT / "fixtures" / "problems.json"

DEFAULT_PROFILE_ID = "local-programmer"


def _resolve_db_url(db_url: str | None = None) -> str:
    url = db_url or os.getenv("DATABASE_URL")
    if url:
        return url
    DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"


def create_db_engine(db_url: str | None = None):
    resolved = _resolve_db_url(db_url)
    is_sqlite = resolved.startswith("sqlite")
    if resolved.startswith("sqlite:///"):
        raw_path = resolved.replace("sqlite:///", "", 1)
        if raw_path and raw_path != ":memory:":
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine_kwargs: dict = {"connect_args": connect_args, "future": True, "pool_pre_ping": True}

    # Serverless databases (e.g. Azure SQL Serverless) benefit from NullPool so idle
    # connections do not block auto-pause and waste free monthly vCore-seconds.
    use_null_pool = os.getenv("DB_USE_NULL_POOL", "false").strip().lower() in {"1", "true", "yes"}
    if use_null_pool and not is_sqlite:
        engine_kwargs["poolclass"] = NullPool
    elif not is_sqlite:
        engine_kwargs["pool_size"] = int(os.getenv("DB_POOL_SIZE", "5"))
        engine_kwargs["max_overflow"] = int(os.getenv("DB_MAX_OVERFLOW", "5"))
        engine_kwargs["pool_recycle"] = int(os.getenv("DB_POOL_RECYCLE_SECONDS", "300"))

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


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
