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
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import inspect
from sqlalchemy.orm import sessionmaker

from database.db import DEFAULT_PROFILE_ID, create_db_engine, init_schema
from database.models import (
    AIAnalysisRecord,
    MistakeEntity,
    MutationReportRecord,
    Problem,
    Profile,
    SubmissionRecord,
    TestResultRecord,
    UserAccount,
    UserSession,
    ValidationSession,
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


def migrate_database(source_url: str, target_url: str) -> dict[str, Any]:
    """Idempotently copy all CodeDNA tables from source_url to target_url and verify counts."""
    src_engine = create_db_engine(source_url)
    dst_engine = create_db_engine(target_url)
    try:
        init_schema(dst_engine)
        SrcSession = sessionmaker(bind=src_engine, future=True)
        DstSession = sessionmaker(bind=dst_engine, future=True)

        report: dict[str, Any] = {
            "tables": {},
            "legacy_shared_profile_records": {},
            "verified": True,
        }

        with SrcSession() as src_db, DstSession() as dst_db:
            for model in MIGRATION_MODELS:
                table_name = model.__tablename__
                pk_cols = [c.name for c in inspect(model).primary_key]
                col_names = [c.name for c in inspect(model).columns]

                src_rows = src_db.query(model).all()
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
                    inserted += 1

                dst_db.commit()
                dst_count = dst_db.query(model).count()
                src_count = len(src_rows)
                matched = dst_count >= src_count
                if not matched:
                    report["verified"] = False

                report["tables"][table_name] = {
                    "source_count": src_count,
                    "inserted": inserted,
                    "skipped_existing": skipped,
                    "target_count": dst_count,
                    "count_ok": matched,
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
