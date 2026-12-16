"""Regression tests for PostgreSQL backup & disaster-recovery hardening (Phase 3)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from database.db import init_db
from database.models import Profile, UserAccount
from scripts.backup_postgres_r2 import (
    main as backup_main,
    secure_delete_file,
    verify_restored_database,
)


def _create_sqlite_db(db_path: Path, *, alembic_rev: str = "0007_hybrid_integration_hardening") -> str:
    url = f"sqlite:///{db_path.as_posix()}"
    eng = create_engine(url, future=True)
    try:
        init_db(eng, seed=True)
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(64) NOT NULL)"))
            conn.execute(text("DELETE FROM alembic_version"))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:rev)"), {"rev": alembic_rev})
            conn.execute(
                text(
                    "INSERT INTO profiles (profile_id, display_name, preferences, created_at) "
                    "VALUES ('dr-prof-1', 'DR User', '{}', CURRENT_TIMESTAMP)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO user_accounts (user_id, email, display_name, password_hash, profile_id, is_active, created_at) "
                    "VALUES ('dr-user-1', 'dr@example.com', 'DR User', 'hash', 'dr-prof-1', 1, CURRENT_TIMESTAMP)"
                )
            )
    finally:
        eng.dispose()
    return url


def test_secure_delete_file_removes_plaintext_file(tmp_path: Path) -> None:
    secret_file = tmp_path / "plain.dump"
    secret_file.write_bytes(b"SENSITIVE_PG_DUMP_BYTES" * 100)
    assert secret_file.exists()
    secure_delete_file(secret_file)
    assert not secret_file.exists()
    # Idempotent on missing file
    secure_delete_file(secret_file)


def test_backup_main_removes_generated_plaintext_dump_after_encryption(tmp_path: Path, monkeypatch) -> None:
    out_dir = tmp_path / "backups"
    out_dir.mkdir()

    def fake_pg_dump(db_url: str, output_path: Path) -> Path:
        output_path.write_bytes(b"PGDMP-FAKE-CUSTOM-DUMP-CONTENT")
        return output_path

    monkeypatch.setattr("scripts.backup_postgres_r2.run_pg_dump", fake_pg_dump)
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", "unit-test-strong-passphrase-32-chars!!")
    monkeypatch.setenv("DIRECT_DATABASE_URL", "postgresql://fake:fake@localhost:5432/fake")
    monkeypatch.delenv("HEALTHCHECKS_PING_URL", raising=False)

    rc = backup_main(["--output-dir", str(out_dir), "--local-only", "--verify-restore"])
    assert rc == 0

    # Encrypted artifact and manifest exist; NO plaintext .dump or .verify.dump files remain!
    files = [p.name for p in out_dir.iterdir()]
    assert any(name.endswith(".dump.enc") for name in files)
    assert any(name.endswith(".manifest.json") for name in files)
    assert not any(name.endswith(".dump") for name in files)


def test_verify_restored_database_passes_on_matching_schema_counts_and_fks(tmp_path: Path) -> None:
    src_url = _create_sqlite_db(tmp_path / "source.db")
    dst_url = _create_sqlite_db(tmp_path / "restored.db")

    result = verify_restored_database(dst_url, source_url=src_url, expected_alembic_revision="0007_hybrid_integration_hardening")
    assert result["verified"] is True
    assert result["alembic_revision"] == "0007_hybrid_integration_hardening"
    assert result["table_counts"]["user_accounts"] == 1
    assert result["table_counts"]["problems"] >= 5
    assert all(count == 0 for count in result["fk_orphans"].values())


def test_verify_restored_database_rejects_alembic_mismatch_row_mismatch_and_fk_orphan(tmp_path: Path) -> None:
    src_url = _create_sqlite_db(tmp_path / "source.db", alembic_rev="0007_hybrid_integration_hardening")
    dst_url = _create_sqlite_db(tmp_path / "restored_bad.db", alembic_rev="0006_old_rev")

    # Also introduce a row-count mismatch and an orphaned FK row in restored_bad.db
    eng = create_engine(dst_url, future=True)
    try:
        with eng.begin() as conn:
            conn.execute(text("PRAGMA foreign_keys = OFF"))
            conn.execute(
                text(
                    "INSERT INTO user_accounts (user_id, email, display_name, password_hash, profile_id, is_active, created_at) "
                    "VALUES ('orphan-u', 'orphan@example.com', 'Orphan', 'hash', 'missing-profile', 1, CURRENT_TIMESTAMP)"
                )
            )
    finally:
        eng.dispose()

    with pytest.raises(RuntimeError) as exc_info:
        verify_restored_database(dst_url, source_url=src_url)
    msg = str(exc_info.value)
    assert "Alembic revision mismatch" in msg
    assert "Row-count mismatch on user_accounts" in msg
    assert "Foreign-key orphan violation on user_accounts.profile_id->profiles.profile_id" in msg
