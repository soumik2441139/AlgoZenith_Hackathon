# Provider Cost Accounting & Budget Enforcement

## Normalized Usage Telemetry

Every provider invocation returns a `ProviderUsageRecord`:
- `provider_id`, `role` (`reference` | `candidate` | `mutant`)
- `startup_ms`, `compile_ms`, `execution_ms`, `teardown_ms`
- `estimated_cost_usd` (conservative upper-bound estimate)

## Pre-Admission Spending Controls

Before dispatching any paid sandbox workload:
1. **Atomic PostgreSQL Ledger Reservation:** Capacity is reserved atomically in Neon PostgreSQL (`worker_runtime_ledger` / `ai_spending_ledger`) before admitting a job.
2. **Conservative Ceiling:** Reservations include startup overhead, compilation, batch execution, and teardown buffer.
3. **Settlement & Release:** On completion or failure, actual elapsed runtime is settled and unused reservation is released; zero leaked reservations are permitted.
4. **Hard Caps (Current Staging):**
   - Modal application cap: **$0.50 USD**
   - OpenAI (`gpt-4o-mini`) application cap: **$0.50 USD**
   - Azure recurring monthly target: **≤ ₹500 INR/month** (with emergency stop & watchdog controls).
5. **No Silent Paid Fallback:** Disabled/unconfigured providers fail closed and never silently route to a chargeable provider.
