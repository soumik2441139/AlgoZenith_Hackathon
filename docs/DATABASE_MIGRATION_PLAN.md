# CodeDNA — Database Architecture & PostgreSQL Migration Plan

## 1. Current SQLite Stabilization (Phase 1 — Implemented)
- Enabled `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`, and `PRAGMA synchronous=NORMAL` in [`database/db.py`](../database/db.py).
- Added composite indexes: `ix_session_profile_started(profile_id, started_at)`, `ix_mistake_profile_last_obs(profile_id, last_observed_at)`, and `ix_user_sessions_profile_expires(profile_id, expires_at)`.
- Short-transaction discipline: initial session creation commits immediately before awaiting remote AI/validation HTTP calls; final results and failure states commit in separate short transactions.
- Non-destructive column migration helper (`_ensure_non_destructive_columns`) preserves existing production SQLite data.

## 2. Planned PostgreSQL Migration Strategy (Phase 2 — Not Executed Yet)
SQLite in WAL mode handles single-node moderate concurrency cleanly, but multi-instance backend scaling requires PostgreSQL:
1. **Introduce Alembic migrations** (`alembic init migrations`) targeting SQLAlchemy `Base.metadata` (`database/models.py` already uses portable SQLAlchemy types).
2. **Provision Azure Database for PostgreSQL Flexible Server** (private VNet endpoint) and install `psycopg[binary]` in `backend/requirements.txt`.
3. **One-time offline data export/import script** migrating `profiles`, `user_accounts`, `problems`, `submissions`, `validation_sessions`, `test_results`, `ai_analyses`, `mistake_records`, and `mutation_reports` with row-count and foreign-key verification.
4. **Cutover & Rollback:** Switch `DATABASE_URL=postgresql+psycopg://...` during a brief maintenance window while retaining the SQLite volume snapshot for instant rollback.
