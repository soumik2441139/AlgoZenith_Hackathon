"""Migration release regressions with frozen pre-auth schema from ec7d230.

Historical SQL below was rendered from that commit's models, not current metadata.
"""
import sqlite3
import os
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import text, inspect, select, Table, MetaData
from sqlalchemy.orm import Session
from database.db import create_db_engine, init_db, init_schema
from database.models import Base, Problem, Profile, UsageQuotaRecord
from scripts.db_backup_and_migrate import migrate_database

HISTORICAL_DDL = r"""
CREATE TABLE problems (
	problem_id VARCHAR(80) NOT NULL, 
	title VARCHAR(200) NOT NULL, 
	difficulty VARCHAR(32) NOT NULL, 
	category VARCHAR(64) NOT NULL, 
	statement TEXT NOT NULL, 
	input_format TEXT NOT NULL, 
	output_format TEXT NOT NULL, 
	constraints JSON NOT NULL, 
	formal_schema JSON NOT NULL, 
	sample_cases JSON NOT NULL, 
	default_strategies JSON NOT NULL, 
	hints JSON NOT NULL, 
	reference_solution TEXT NOT NULL, 
	flawed_candidate TEXT NOT NULL, 
	known_counterexamples JSON NOT NULL, 
	extra_mutants JSON NOT NULL, 
	supported_languages JSON NOT NULL, 
	is_curated BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (problem_id)
)

;

CREATE TABLE profiles (
	profile_id VARCHAR(64) NOT NULL, 
	display_name VARCHAR(120) NOT NULL, 
	preferences JSON NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (profile_id)
)

;

CREATE TABLE submissions (
	submission_id VARCHAR(64) NOT NULL, 
	problem_id VARCHAR(80) NOT NULL, 
	profile_id VARCHAR(64) NOT NULL, 
	parent_submission_id VARCHAR(64), 
	revision_number INTEGER NOT NULL, 
	language VARCHAR(32) NOT NULL, 
	source_code TEXT NOT NULL, 
	label VARCHAR(120), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (submission_id), 
	FOREIGN KEY(problem_id) REFERENCES problems (problem_id), 
	FOREIGN KEY(profile_id) REFERENCES profiles (profile_id), 
	FOREIGN KEY(parent_submission_id) REFERENCES submissions (submission_id)
)

;

CREATE TABLE validation_sessions (
	session_id VARCHAR(64) NOT NULL, 
	submission_id VARCHAR(64), 
	problem_id VARCHAR(80) NOT NULL, 
	profile_id VARCHAR(64) NOT NULL, 
	mode VARCHAR(32) NOT NULL, 
	workflow_status VARCHAR(32) NOT NULL, 
	verdict VARCHAR(40), 
	config JSON NOT NULL, 
	stages JSON NOT NULL, 
	service_status JSON NOT NULL, 
	summary_metrics JSON NOT NULL, 
	explanation JSON, 
	error JSON, 
	is_simulated BOOLEAN NOT NULL, 
	data_source VARCHAR(32) NOT NULL, 
	started_at DATETIME NOT NULL, 
	completed_at DATETIME, 
	PRIMARY KEY (session_id), 
	FOREIGN KEY(submission_id) REFERENCES submissions (submission_id), 
	FOREIGN KEY(problem_id) REFERENCES problems (problem_id), 
	FOREIGN KEY(profile_id) REFERENCES profiles (profile_id)
)

;

CREATE TABLE ai_analyses (
	id INTEGER NOT NULL, 
	session_id VARCHAR(64) NOT NULL, 
	analysis_type VARCHAR(40) NOT NULL, 
	provider VARCHAR(64), 
	model VARCHAR(80), 
	verification_status VARCHAR(40) NOT NULL, 
	is_simulated BOOLEAN NOT NULL, 
	payload JSON NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(session_id) REFERENCES validation_sessions (session_id)
)

;

CREATE TABLE mistake_records (
	mistake_id VARCHAR(64) NOT NULL, 
	fingerprint VARCHAR(128) NOT NULL, 
	profile_id VARCHAR(64) NOT NULL, 
	category VARCHAR(64) NOT NULL, 
	problem_id VARCHAR(80) NOT NULL, 
	submission_id VARCHAR(64) NOT NULL, 
	session_id VARCHAR(64) NOT NULL, 
	last_session_id VARCHAR(64) NOT NULL, 
	affected_problems JSON NOT NULL, 
	counterexample_input TEXT, 
	verified_behavior TEXT, 
	inferred_explanation TEXT, 
	hints JSON NOT NULL, 
	classification_status VARCHAR(32) NOT NULL, 
	correction_status VARCHAR(32) NOT NULL, 
	recurrence_count INTEGER NOT NULL, 
	is_simulated BOOLEAN NOT NULL, 
	first_observed_at DATETIME NOT NULL, 
	last_observed_at DATETIME NOT NULL, 
	PRIMARY KEY (mistake_id), 
	CONSTRAINT uq_profile_fingerprint UNIQUE (profile_id, fingerprint), 
	FOREIGN KEY(profile_id) REFERENCES profiles (profile_id), 
	FOREIGN KEY(problem_id) REFERENCES problems (problem_id), 
	FOREIGN KEY(submission_id) REFERENCES submissions (submission_id), 
	FOREIGN KEY(session_id) REFERENCES validation_sessions (session_id)
)

;

CREATE TABLE mutation_reports (
	id INTEGER NOT NULL, 
	session_id VARCHAR(64) NOT NULL, 
	total_mutants INTEGER NOT NULL, 
	executable_mutants INTEGER NOT NULL, 
	compilation_invalid_mutants INTEGER NOT NULL, 
	detected_mutants INTEGER NOT NULL, 
	surviving_mutants INTEGER NOT NULL, 
	mutation_detection_rate FLOAT NOT NULL, 
	tests_generated INTEGER NOT NULL, 
	tests_executed INTEGER NOT NULL, 
	mutants JSON NOT NULL, 
	matrix JSON NOT NULL, 
	diagnostics TEXT, 
	is_simulated BOOLEAN NOT NULL, 
	data_source VARCHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (session_id), 
	FOREIGN KEY(session_id) REFERENCES validation_sessions (session_id)
)

;

CREATE TABLE test_results (
	id INTEGER NOT NULL, 
	session_id VARCHAR(64) NOT NULL, 
	test_id VARCHAR(64) NOT NULL, 
	strategy_id VARCHAR(80) NOT NULL, 
	input_data TEXT NOT NULL, 
	expected_output TEXT, 
	actual_output TEXT, 
	verdict VARCHAR(40) NOT NULL, 
	execution_status VARCHAR(40) NOT NULL, 
	runtime_ms FLOAT, 
	memory_kb INTEGER, 
	diagnostics TEXT, 
	counterexample JSON, 
	PRIMARY KEY (id), 
	FOREIGN KEY(session_id) REFERENCES validation_sessions (session_id)
)

;"""


def url(path):
    return f"sqlite:///{path.as_posix()}"


def test_conflict_rolls_back_all_prior_table_inserts(tmp_path):
    source, target = tmp_path / "src.db", tmp_path / "dst.db"
    eng = create_db_engine(url(source))
    init_db(eng)
    eng.dispose()
    eng = create_db_engine(url(target))
    init_db(eng)
    with Session(eng) as db:
        db.get(Problem, "max-element-negative").title = "Existing conflicting title"
        db.commit()
    src = create_db_engine(url(source))
    with Session(src) as db:
        db.add(Profile(profile_id="new-profile", display_name="New", preferences={}))
        db.commit()
    src.dispose()
    report = migrate_database(url(source), url(target))
    assert report["verified"] is False
    with Session(eng) as db:
        assert db.get(Profile, "new-profile") is None
        assert db.get(Problem, "max-element-negative").title == "Existing conflicting title"
    eng.dispose()


def test_late_insert_error_rolls_back_prior_tables(tmp_path):
    from sqlalchemy import event
    source, target = tmp_path / "src.db", tmp_path / "dst.db"
    eng = create_db_engine(url(source))
    init_db(eng)
    eng.dispose()
    actual_factory = create_db_engine
    def factory(db_url):
        engine = actual_factory(db_url)
        if db_url == url(target):
            @event.listens_for(engine, "before_cursor_execute")
            def fail(conn, cursor, statement, parameters, context, many):
                if statement.startswith("INSERT INTO problems"):
                    raise RuntimeError("injected later-table failure")
        return engine
    with patch("scripts.db_backup_and_migrate.create_db_engine", side_effect=factory):
        with pytest.raises(RuntimeError, match="injected"):
            migrate_database(url(source), url(target))
    eng = create_db_engine(url(target))
    with Session(eng) as db:
        assert db.query(Profile).count() == 0
    eng.dispose()


def test_usage_counters_are_preserved(tmp_path):
    source, target = tmp_path / "src.db", tmp_path / "dst.db"
    eng = create_db_engine(url(source))
    init_db(eng)
    with Session(eng) as db:
        db.add(UsageQuotaRecord(day_utc="2026-12-14", bucket="validation", scope_key="u", count=7))
        db.commit()
    eng.dispose()
    report = migrate_database(url(source), url(target))
    assert report["tables"]["usage_quotas"]["source_count"] == 1
    eng = create_db_engine(url(target))
    with Session(eng) as db:
        assert db.get(UsageQuotaRecord, ("2026-12-14", "validation", "u")).count == 7
    eng.dispose()


def test_sqlite_source_is_one_snapshot_despite_concurrent_writer(tmp_path):
    from sqlalchemy import event
    source, target = tmp_path / "src.db", tmp_path / "dst.db"
    eng = create_db_engine(url(source))
    init_db(eng)
    with Session(eng) as db:
        original_title = db.get(Problem, "max-element-negative").title
    eng.dispose()
    actual_factory = create_db_engine
    changed = []
    def factory(db_url):
        engine = actual_factory(db_url)
        if db_url == url(source):
            @event.listens_for(engine, "before_cursor_execute")
            def mutate(conn, cursor, statement, parameters, context, many):
                if statement.startswith("SELECT problems.") and not changed:
                    changed.append(True)
                    with sqlite3.connect(source) as writer:
                        writer.execute("UPDATE problems SET title='Concurrent change' WHERE problem_id='max-element-negative'")
        return engine
    with patch("scripts.db_backup_and_migrate.create_db_engine", side_effect=factory):
        assert migrate_database(url(source), url(target))["verified"]
    assert changed
    eng = create_db_engine(url(target))
    with Session(eng) as db:
        assert db.get(Problem, "max-element-negative").title == original_title
    eng.dispose()


def test_real_pre_auth_schema_migrates_without_source_changes(tmp_path):
    source, target = tmp_path / "historical.db", tmp_path / "current.db"
    with sqlite3.connect(source) as conn:
        conn.executescript(HISTORICAL_DDL)
        before = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    eng = create_db_engine(url(source))
    with eng.begin() as conn:
        _populate_baseline(conn, mistake_table="mistake_records", profile_id="local-programmer")
    eng.dispose()
    report = migrate_database(url(source), url(target))
    assert report["verified"] is True
    with sqlite3.connect(source) as conn:
        assert conn.execute("SELECT sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall() == before
    eng = create_db_engine(url(target))
    with Session(eng) as db:
        legacy = db.get(Profile, "local-programmer")
        assert legacy.display_name == "Legacy"
        assert legacy.created_at.microsecond == 123456
        mutation = db.execute(text("SELECT inconclusive_mutants, complete, mutation_detection_rate_available FROM mutation_reports")).one()
        assert tuple(mutation) == (0, 1, 1)
        assert db.execute(text("SELECT profile_id FROM validation_sessions")).scalar() == "local-programmer"
    eng.dispose()


def test_timestamp_microsecond_mismatch_is_not_silently_accepted(tmp_path):
    source, target = tmp_path / "src.db", tmp_path / "dst.db"
    eng = create_db_engine(url(source))
    init_db(eng)
    eng.dispose()
    assert migrate_database(url(source), url(target))["verified"]
    eng = create_db_engine(url(target))
    with eng.begin() as conn:
        conn.execute(text("UPDATE profiles SET created_at='2026-12-12 01:02:03.999999'"))
    eng.dispose()
    src = create_db_engine(url(source))
    with src.begin() as conn:
        conn.execute(text("UPDATE profiles SET created_at='2026-12-12 01:02:03.111111'"))
    src.dispose()
    assert not migrate_database(url(source), url(target))["verified"]


def test_alembic_head_matches_runtime_schema_and_preserves_baseline_records(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    db_url = url(tmp_path / "baseline.db")
    monkeypatch.setenv("DATABASE_URL", db_url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "0001_initial_foundation")
    eng = create_db_engine(db_url)
    with eng.begin() as conn:
        _populate_baseline(conn)
    eng.dispose()
    command.upgrade(cfg, "head")
    eng = create_db_engine(db_url)
    with eng.connect() as conn:
        differences = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        assert differences == []
        assert conn.execute(text("SELECT display_name FROM profiles WHERE profile_id='legacy'")).scalar() == "Legacy"
        assert conn.execute(text("SELECT execution_status FROM test_results")).scalar() == "unknown"
        analyses = Table("ai_analyses", MetaData(), autoload_with=conn)
        payload = conn.execute(select(analyses.c.payload)).scalar()
        assert payload["legacy_baseline_fields"]["summary"] == "retained summary"
        assert conn.execute(text("SELECT COUNT(*) FROM mistake_records")).scalar() == 1
    eng.dispose()


def _populate_baseline(conn, *, invalid_mistake=False, mistake_table="mistakes", profile_id="legacy"):
    from datetime import datetime
    from sqlalchemy import JSON, Boolean, Integer, Float, DateTime
    # Populate actual 0001 tables, including the wrongly shaped analysis table.
    for name in ("profiles", "problems", "submissions", "validation_sessions",
                 "test_results", "ai_analyses", mistake_table, "mutation_reports"):
        table = Table(name, MetaData(), autoload_with=conn)
        data = {}
        identities = {"profile_id": profile_id, "problem_id": "p1", "submission_id": "s1",
                      "session_id": "ss1", "last_session_id": "ss1", "mistake_id": "m1",
                      "display_name": "Legacy", "summary": "retained summary"}
        for col in table.c:
            if col.nullable:
                data[col.name] = None
            elif col.name in identities:
                data[col.name] = identities[col.name]
            elif isinstance(col.type, JSON):
                data[col.name] = {}
            elif isinstance(col.type, Boolean):
                data[col.name] = False
            elif isinstance(col.type, (Integer, Float)):
                data[col.name] = 1
            elif isinstance(col.type, DateTime):
                data[col.name] = datetime(2026, 12, 12, microsecond=123456)
            else:
                data[col.name] = "legacy-value"
        if name == "ai_analyses" and "summary" in table.c:
            data["summary"] = "retained summary"
        if name == "mistakes" and invalid_mistake:
            data["problem_id"] = "missing-parent"
        conn.execute(table.insert().values(**data))


def test_failed_corrective_alembic_upgrade_preserves_original_schema_and_rows(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    db_url = url(tmp_path / "invalid_baseline.db")
    monkeypatch.setenv("DATABASE_URL", db_url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "0001_initial_foundation")
    eng = create_db_engine(db_url)
    with eng.begin() as conn:
        _populate_baseline(conn, invalid_mistake=True)
    eng.dispose()
    with pytest.raises(RuntimeError, match="foreign-key verification"):
        command.upgrade(cfg, "head")
    eng = create_db_engine(db_url)
    with eng.connect() as conn:
        assert "mistakes" in inspect(conn).get_table_names()
        assert "mistake_records" not in inspect(conn).get_table_names()
        assert conn.execute(text("SELECT COUNT(*) FROM profiles")).scalar() == 1
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0001_initial_foundation"
    eng.dispose()


@pytest.fixture
def postgres16_url():
    """Explicit opt-in only; every test owns and cleans one unique schema."""
    from sqlalchemy.engine import make_url
    configured = os.environ.get("CODEDNA_TEST_POSTGRES_URL")
    if not configured:
        pytest.skip("Set CODEDNA_TEST_POSTGRES_URL for disposable PostgreSQL16 rehearsal")
    configured = make_url(configured).update_query_dict({"connect_timeout": "5"}).render_as_string(hide_password=False)
    schema_name = "codedna_review_" + uuid.uuid4().hex
    base = create_db_engine(configured)
    try:
        with base.begin() as conn:
            assert int(conn.exec_driver_sql("SHOW server_version_num").scalar()) // 10000 == 16
            conn.exec_driver_sql(f'CREATE SCHEMA "{schema_name}"')
        scoped = make_url(configured).update_query_dict({"options": f"-csearch_path={schema_name}"})
        yield scoped.render_as_string(hide_password=False)
    finally:
        # Never drop a database or a caller-supplied schema.
        assert schema_name.startswith("codedna_review_") and len(schema_name) == 47
        with base.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        base.dispose()


def test_postgres16_alembic_baseline_upgrade_preserves_data_and_matches_models(postgres16_url, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    monkeypatch.setenv("DATABASE_URL", postgres16_url)
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "0001_initial_foundation")
    eng = create_db_engine(postgres16_url)
    with eng.begin() as conn:
        _populate_baseline(conn)
    eng.dispose()
    command.upgrade(cfg, "head")
    eng = create_db_engine(postgres16_url)
    try:
        with eng.connect() as conn:
            assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
            assert conn.execute(text("SELECT display_name FROM profiles WHERE profile_id='legacy'")).scalar() == "Legacy"
            assert conn.execute(text("SELECT execution_status FROM test_results")).scalar() == "unknown"
            analyses = Table("ai_analyses", MetaData(), autoload_with=conn)
            assert conn.execute(select(analyses.c.payload)).scalar()["legacy_baseline_fields"]["summary"] == "retained summary"
            assert conn.execute(text("SELECT COUNT(*) FROM mistake_records")).scalar() == 1
            for name in ("test_results", "ai_analyses", "mutation_reports"):
                assert conn.execute(text("SELECT nextval(pg_get_serial_sequence(:name,'id'))"), {"name": name}).scalar() == 2
    finally:
        eng.dispose()


def test_postgres16_copy_is_atomic_idempotent_preserves_quotas_and_sequences(postgres16_url, tmp_path):
    source = tmp_path / "sqlite-to-postgres.db"
    src = create_db_engine(url(source))
    init_schema(src)
    with src.begin() as conn:
        _populate_baseline(conn, mistake_table="mistake_records")
    with Session(src) as db:
        db.add(UsageQuotaRecord(day_utc="2026-12-14", bucket="validation", scope_key="u", count=7))
        db.commit()
    assert migrate_database(url(source), postgres16_url)["verified"]
    repeat = migrate_database(url(source), postgres16_url)
    assert repeat["verified"]
    assert all(table["inserted"] == 0 for table in repeat["tables"].values())
    dst = create_db_engine(postgres16_url)
    try:
        with Session(dst) as db:
            assert db.get(UsageQuotaRecord, ("2026-12-14", "validation", "u")).count == 7
        with dst.begin() as conn:
            for name in ("test_results", "ai_analyses", "mutation_reports"):
                assert conn.execute(text("SELECT nextval(pg_get_serial_sequence(:name,'id'))"), {"name": name}).scalar() == 2
            conn.execute(text("UPDATE problems SET title='Conflicting target' WHERE problem_id='p1'"))
        with Session(src) as db:
            db.add(Profile(profile_id="copy-must-rollback", display_name="New", preferences={}))
            db.commit()
        assert not migrate_database(url(source), postgres16_url)["verified"]
        with Session(dst) as db:
            assert db.get(Profile, "copy-must-rollback") is None
            assert db.get(Problem, "p1").title == "Conflicting target"
    finally:
        src.dispose()
        dst.dispose()


def test_postgres16_source_repeatable_snapshot(postgres16_url, tmp_path):
    from sqlalchemy import event
    eng = create_db_engine(postgres16_url)
    init_schema(eng)
    with eng.begin() as conn:
        _populate_baseline(conn, mistake_table="mistake_records")
    eng.dispose()
    target = tmp_path / "postgres-to-sqlite.db"
    actual_factory = create_db_engine
    changed = []
    def factory(db_url):
        engine = actual_factory(db_url)
        if db_url == postgres16_url:
            @event.listens_for(engine, "before_cursor_execute")
            def mutate(conn, cursor, statement, parameters, context, many):
                if statement.startswith("SELECT problems.") and not changed:
                    changed.append(True)
                    writer = actual_factory(db_url)
                    with writer.begin() as write_conn:
                        write_conn.execute(text("UPDATE problems SET title='Concurrent change' WHERE problem_id='p1'"))
                    writer.dispose()
        return engine
    with patch("scripts.db_backup_and_migrate.create_db_engine", side_effect=factory):
        assert migrate_database(postgres16_url, url(target))["verified"]
    assert changed
    eng = create_db_engine(url(target))
    with Session(eng) as db:
        assert db.get(Problem, "p1").title == "legacy-value"
    eng.dispose()
