# CodeDNA — Phase 1 Production Foundation

This document summarizes the engineering stabilization performed on branch `refactor/production-foundation` (branched from `origin/main` at `ec7d230`).

## 1. Independent Audit of `ec7d230`
| Prior Fix in `ec7d230` | Audit Verdict | Defects Found & Resolved in Phase 1 |
| :--- | :--- | :--- |
| Visitor isolation via `X-Profile-ID` | **Incomplete / Critical Bug** | Client-supplied `X-Profile-ID` was trivially spoofable AND never created a matching `profiles` row, causing `FOREIGN KEY constraint failed` for new visitors. Replaced with server-issued `HttpOnly` sessions (`UserAccount` + `UserSession`). |
| Problem Setter incomplete/inconclusive verdicts | **Incomplete** | `MutationReportRecord` coerced `None` to `0.0` and dropped `complete` / `inconclusive_mutants`. `dashboard_summary` summed nullable rates without guarding `None`. `ProblemSetterPage.tsx` still displayed `0%`. Fixed end-to-end across DB, backend, and UI. |
| SQLite transaction locking | **Partially Fixed** | `db.commit()` before remote awaits released the lock, but mid-workflow exceptions left sessions stuck in `validating`/`analyzing` and SQLite lacked `WAL` mode + `busy_timeout=5000`. Fixed with WAL pragmas, composite indexes, and `try/except` failure-state recovery. |
| Frontend mid-run problem switching | **Partially Fixed** | `ProgrammerWorkspacePage.tsx` guarded `problem_id` but not same-problem out-of-order responses, and `ProblemSetterPage.tsx` had no switch guard. Added monotonic `requestSeqRef` + disabled selectors during active runs in both workspaces. |

## 2. Asynchronous Job Queue Recommendation
Currently, `POST /api/v1/validation/sessions` and `POST /api/v1/test-suites/evaluate` execute synchronously over HTTP (bounded by `SERVICE_TIMEOUT_SECONDS=150`). This is appropriate for single-node/low-concurrency Phase 1 operation because SQLite locks are no longer held across remote awaits.
- **When to introduce a persistent job queue (Phase 2+):** Once concurrent users exceed ~10 simultaneous C++17 sandbox runs or PostgreSQL migration is completed, move execution behind a lightweight queue (e.g., PostgreSQL `SKIP LOCKED` worker or Redis/ARQ) with `POST /sessions` returning `202 Accepted` and polling/SSE updates.
