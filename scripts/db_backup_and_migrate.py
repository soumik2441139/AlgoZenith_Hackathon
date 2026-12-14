"""Reproducible SQLite online backup and idempotent cross-database migration utility.

Preserves:
  - Profile, UserAccount, UserSession, Problem, SubmissionRecord,
    ValidationSession, TestResultRecord, AIAnalysisRecord,
    MistakeEntity, MutationReportRecord
  - All primary keys, timestamps, JSON fields, and foreign-key relationships
  - Never reassigns legacy `local-programmer` records to authenticated accounts

Usage:
  # Consistent online SQLite backup
  python scripts/db_backup_and_migrate.py backup --source /data/codedna.db --dest /backups/codedna-backup.db

  # Idempotent migration rehearsal (SQLite -> SQLite / PostgreSQL / Azure SQL)
  python scripts/db_backup_and_migrate.py migrate \
      --source-url sqlite:///source.db \
      --target-url sqlite:///target.db
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import MetaData, Table, inspect, select, text
from sqlalchemy.orm import sessionmaker

from database.db import DEFAULT_PROFILE_ID, create_db_engine, init_schema
from database.models import (
    AIAnalysisRecord,
    AISpendLedger,
    AISpendReservationRecord,
    AsyncValidationJob,
    ExecutionSpendLedger,
    ExecutionSpendReservation,
    JobDispatchOutbox,
    MistakeEntity,
    MutationReportRecord,
    Problem,
    Profile,
    SandboxCleanupFailure,
    SubmissionRecord,
    TestResultRecord,
    UserAccount,
    UserSession,
    UsageQuotaRecord,
    ValidationSession,
    WorkerRuntimeLedger,
)

# Ordered strictly by foreign-key parent -> child dependencies
MIGRATION_MODELS = [
    Profile,
    UserAccount,
    UserSession,
    Problem,
    SubmissionRecord,
    ValidationSession,
    TestResultRecord,
    AIAnalysisRecord,
    MistakeEntity,
    MutationReportRecord,
    UsageQuotaRecord,
    AsyncValidationJob,
    WorkerRuntimeLedger,
    JobDispatchOutbox,
    AISpendLedger,
    AISpendReservationRecord,
    ExecutionSpendLedger,
    ExecutionSpendReservation,
    SandboxCleanupFailure,
]


def backup_sqlite_online(source_path: Path, dest_path: Path) -> dict[str, Any]:
    """Create a transactionally consistent backup of a live SQLite (WAL) database."""
    if not source_path.is_file():
        raise FileNotFoundError(f"Source SQLite file not found: {source_path}")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(source_path)) as src, sqlite3.connect(str(dest_path)) as dst:
        src.backup(dst)
    return {
        "status": "ok",
        "source": str(source_path),
        "destination": str(dest_path),
        "bytes": dest_path.stat().st_size,
    }


def _table_content_checksum(rows: list[Any], col_names: list[str], pk_cols: list[str]) -> str:
    """Compute a deterministic SHA-256 content checksum over all migrated columns (Finding #17)."""
    normalized = []
    for row in rows:
        item = {}
        for col in col_names:
            val = getattr(row, col)
            if isinstance(val, datetime):
                if val.tzinfo is not None:
                    val = val.astimezone(timezone.utc)
                item[col] = val.replace(tzinfo=None).isoformat(timespec="microseconds")
            else:
                item[col] = val
        sort_key = tuple(str(item[c]) for c in pk_cols)
        normalized.append((sort_key, item))
    normalized.sort(key=lambda pair: pair[0])
    payload = json.dumps([item for _, item in normalized], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def migrate_database(source_url: str, target_url: str) -> dict[str, Any]:
    """Copy one consistent source snapshot; commit target data only after full verification.

    Target schema initialization is additive and precedes the data transaction.
    Target data must be empty or identical; any conflict rolls all inserted rows back.
    """
    src_engine = create_db_engine(source_url)
    dst_engine = create_db_engine(target_url)
    try:
        init_schema(dst_engine)
        DstSession = sessionmaker(bind=dst_engine, future=True)

        report: dict[str, Any] = {
            "tables": {},
            "legacy_shared_profile_records": {},
            "verified": True,
        }

        with src_engine.connect() as src_conn, DstSession() as dst_db:
            if src_engine.dialect.name == "postgresql":
                src_conn = src_conn.execution_options(isolation_level="REPEATABLE READ")
            elif src_engine.dialect.name != "sqlite":
                raise ValueError("Snapshot migration supports SQLite and PostgreSQL sources only")
            src_conn.begin()
            if src_engine.dialect.name == "sqlite":
                # sqlite3's legacy mode does not BEGIN for SELECT; make its
                # read snapshot explicit before even reflecting the first table.
                src_conn.exec_driver_sql("BEGIN")
            else:
                src_conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            source_tables = set(inspect(src_conn).get_table_names())
            dst_db.begin()
            for model in MIGRATION_MODELS:
                table_name = model.__tablename__
                pk_cols = [c.name for c in inspect(model).primary_key]
                col_names = [c.name for c in inspect(model).columns]

                if table_name not in source_tables:
                    if model not in {
                        UserAccount,
                        UserSession,
                        UsageQuotaRecord,
                        AsyncValidationJob,
                        WorkerRuntimeLedger,
                        JobDispatchOutbox,
                        AISpendLedger,
                        AISpendReservationRecord,
                        ExecutionSpendLedger,
                        ExecutionSpendReservation,
                        SandboxCleanupFailure,
                    }:
                        raise ValueError(f"Required source table is missing: {table_name}")
                    src_rows = []  # pre-auth / pre-quota / pre-payg historical schema
                else:
                    source_table = Table(table_name, MetaData(), autoload_with=src_conn)
                    missing = set(col_names) - set(source_table.c.keys())
                    historical_defaults = {}
                    if model is MutationReportRecord:
                        historical_defaults = {
                            "inconclusive_mutants": 0,
                            "complete": True,
                            "mutation_detection_rate_available": True,
                        }
                    elif model is AsyncValidationJob:
                        historical_defaults = {
                            "finalization_status": "pending",
                            "finalization_attempts": 0,
                            "finalization_error": None,
                            "raw_engine_report": None,
                            "raw_target_status": None,
                        }
                    elif model is JobDispatchOutbox:
                        historical_defaults = {
                            "lease_token": None,
                            "lease_expires_at": None,
                        }
                    if missing - historical_defaults.keys():
                        raise ValueError(f"Unsupported source columns in {table_name}: {sorted(missing)}")
                    if set(source_table.c.keys()) - set(col_names):
                        raise ValueError(f"Unmapped source columns in {table_name}")
                    src_rows = [SimpleNamespace(**dict(row), **{
                        key: historical_defaults[key] for key in missing
                    }) for row in src_conn.execute(select(source_table)).mappings()]
                if model is SubmissionRecord:
                    pending = {row.submission_id: row for row in src_rows}
                    src_rows = []
                    while pending:
                        ready = [row for row in pending.values() if row.parent_submission_id not in pending]
                        if not ready:
                            raise ValueError("Cyclic submission ancestry requires manual reconciliation")
                        for row in ready:
                            src_rows.append(pending.pop(row.submission_id))
                inserted = 0
                skipped = 0

                for row in src_rows:
                    pk_val = (
                        getattr(row, pk_cols[0])
                        if len(pk_cols) == 1
                        else tuple(getattr(row, c) for c in pk_cols)
                    )
                    if dst_db.get(model, pk_val) is not None:
                        skipped += 1
                        continue
                    data = {col: getattr(row, col) for col in col_names}
                    dst_db.add(model(**data))
                    if model is SubmissionRecord:
                        dst_db.flush()  # honor self-referential parent ordering
                    inserted += 1

                dst_db.flush()
                dst_rows = dst_db.query(model).all()
                dst_count = len(dst_rows)
                src_count = len(src_rows)
                src_checksum = _table_content_checksum(src_rows, col_names, pk_cols)
                dst_checksum = _table_content_checksum(dst_rows, col_names, pk_cols)
                matched = (dst_count == src_count) and (src_checksum == dst_checksum)
                if not matched:
                    report["verified"] = False

                report["tables"][table_name] = {
                    "source_count": src_count,
                    "inserted": inserted,
                    "skipped_existing": skipped,
                    "target_count": dst_count,
                    "source_checksum": src_checksum[:16],
                    "target_checksum": dst_checksum[:16],
                    "content_verified": matched,
                    "count_ok": dst_count == src_count,
                }

                # Explicitly track legacy shared-profile records so they are never reassigned
                if "profile_id" in col_names:
                    legacy_cnt = (
                        dst_db.query(model)
                        .filter(getattr(model, "profile_id") == DEFAULT_PROFILE_ID)
                        .count()
                    )
                    if legacy_cnt > 0:
                        report["legacy_shared_profile_records"][table_name] = legacy_cnt

            if report["verified"]:
                if dst_engine.dialect.name == "postgresql":
                    for name in ("test_results", "ai_analyses", "mutation_reports"):
                        dst_db.execute(text(
                            "SELECT setval(pg_get_serial_sequence(:table_name, 'id'), "
                            "COALESCE((SELECT MAX(id) FROM " + name + "), 1), "
                            "EXISTS(SELECT 1 FROM " + name + "))"), {"table_name": name})
                dst_db.commit()
            else:
                dst_db.rollback()
            report["rolled_back"] = not report["verified"]

        return report
    finally:
        src_engine.dispose()
        dst_engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="CodeDNA SQLite backup and cross-DB migration utility.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bak = sub.add_parser("backup", help="Create a consistent online SQLite backup.")
    p_bak.add_argument("--source", required=True, type=Path)
    p_bak.add_argument("--dest", required=True, type=Path)

    p_mig = sub.add_parser("migrate", help="Idempotently migrate data and verify record counts.")
    p_mig.add_argument("--source-url", required=True)
    p_mig.add_argument("--target-url", required=True)

    args = parser.parse_args()
    if args.cmd == "backup":
        res = backup_sqlite_online(args.source, args.dest)
    else:
        res = migrate_database(args.source_url, args.target_url)
    print(json.dumps(res, indent=2))
    return 0 if res.get("verified", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
