# Asynchronous Counterexample Minimization (`backend/app/orchestration/async_minimization.py`)

## Lifecycle States
`pending` → `running` → `completed` | `failed` | `timed_out` | `skipped`

## Workflow
1. When `async_minimization=True`, `Engine.validate()` skips blocking inline reduction and returns the authoritative verdict (`verified_failure`) + durable original failing testcase + expected/actual outputs immediately (`minimization_status="pending"`).
2. `schedule_async_minimization()` atomically persists `minimization_status="pending"` on `ValidationSession` and enqueues an idempotent (`idempotency_key="minimize:<session_id>"`) `mode="minimize"` job in the existing PostgreSQL `async_jobs` + `job_dispatch_outbox` + QStash pipeline (no new queue platform).
3. Background worker claims the job with a cryptographic `lease_token` fencing token, executes reduction under strict time/attempt budgets, and calls `apply_minimization_result()`.

## Reliability Invariants
- **Original Counterexample Preservation:** `original_input` is NEVER overwritten or discarded.
- **Verdict Immutability:** A failed, timed-out, or cancelled minimization NEVER flips a verified failure into a pass.
- **No Fabricated Reductions:** `reduced_input` is persisted ONLY when `reduction_succeeded=True`, `reproduced_failure=True`, and `len(reduced_input) < len(original_input)`.
- **Fencing & Idempotency:** Stale workers presenting an expired/mismatched `lease_token` raise `PermissionError`; duplicate terminal commits are no-ops; reserved worker capacity is released cleanly on terminal transitions.
