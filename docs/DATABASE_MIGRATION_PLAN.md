# CodeDNA database migration verification

SQLite WAL remains the current local-first store. Migration utilities do not authorize a production cutover or paid database provisioning. All release rehearsals use disposable databases and require a verified backup before any authorized real migration.

## Data-copy utility

`scripts/db_backup_and_migrate.py backup` uses SQLite's online backup API. `migrate` supports SQLite and PostgreSQL sources and targets. It reads one explicit SQLite read transaction or PostgreSQL repeatable-read, read-only snapshot. It never upgrades or seeds the source schema.

The target data is copied in a single transaction, with foreign-key parent tables first. Every table is verified by count and full-content checksum, including microsecond timestamps. Quota counters are included. Existing primary keys are accepted only when the resulting complete target content matches the source. Any conflict, unexpected extra target rows, or content mismatch returns `verified: false`, `rolled_back: true` and rolls back all attempted inserts. An insertion or database error raises and also rolls back. Table metrics on a failed report describe the attempted transaction, not committed rows.

Target schema initialization is additive and precedes the data transaction; an unsuccessful copy may leave empty tables or additive columns, but no partially copied application rows. Use an empty disposable target. Stop target writers during a real copy. PostgreSQL generated-ID sequences are advanced after verified copying.

Historical pre-auth compatibility is bounded to the frozen schema from `ec7d230`: absent auth/quota tables become empty, and the three subsequently added mutation-completeness columns receive their documented historical defaults. Unknown/missing columns outside this mapping fail rather than silently discard data. Legacy `local-programmer` ownership remains unchanged. This compatibility does not certify every arbitrary historical schema.

## Alembic schema correction

`0001_initial_foundation` is retained unchanged as historical migration history. Its original DDL differs from runtime models: the mistake table name, AI analysis representation, missing execution status, several types, nullability, indexes and constraints were inconsistent.

`0002_schema_integrity` is an explicit forward correction with frozen canonical DDL. It preserves existing records transactionally while rebuilding the affected application tables. It works both after the original baseline and against an equivalent stamped application schema; it does not import current `Base.metadata`. Legacy AI fields remain under `payload.legacy_baseline_fields`. Missing historical test execution status becomes `unknown`, not an inferred verified execution. Concurrent writers must be stopped, and the maintenance process needs enough memory to hold the existing application tables. Unknown historical columns, conflicting populated mistake tables, invalid foreign keys, or cyclic submission ancestry abort rather than discard records.

SQLite DDL begins an explicit transaction and verifies foreign keys before completion. PostgreSQL uses transactional DDL and restores generated-ID sequences. Corrective downgrade is deliberately rejected: use a verified backup for recovery. These guarantees apply to the migration transaction; backups and a separately authorized cutover remain necessary.

## Local evidence and commands

From the repository root, with development dependencies installed:

```sh
python -m pytest backend/tests/test_release_migration_integrity.py backend/tests/test_cost_and_migration.py backend/tests/test_deep_audit_regressions.py
```

Tests cover cross-table rollback on conflicts and injected later-table failures, concurrent SQLite source writes, quota preservation, microsecond changes, an actual frozen pre-auth schema, canonical-schema parity after Alembic upgrade, populated original-baseline preservation, and failure rollback.

Set `CODEDNA_TEST_POSTGRES_URL` to a disposable PostgreSQL 16 database to enable three additional integration tests. Each creates and removes its own unique schema; no test drops the database or a caller-supplied schema. The backend CI job supplies a disposable PostgreSQL 16 service. Without this opt-in URL, these three tests are explicitly skipped.

Local rehearsal on 2026-12-14: PostgreSQL 16.16 (`postgres:16-alpine`, image ID `sha256:38fc304aa5b136f221507ef048367b45c83eb46f171b72bb944de128966a79d6`), localhost-only ephemeral container. All 11 migration tests passed: 8 SQLite and 3 real PostgreSQL tests. PostgreSQL evidence covers populated 0001-to-0002 schema parity, retained records, generated-ID sequences, SQLite-to-PostgreSQL quota preservation/idempotence/conflict rollback, and PostgreSQL-to-SQLite repeatable-read snapshots during concurrent source writes. All test schemas and the ephemeral container were removed afterward. These are disposable compatibility rehearsals, not production deployment evidence. No production data or infrastructure is changed by these tests.
