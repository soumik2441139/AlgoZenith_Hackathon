# Provider Routing and Safe Failover

## Configuration-Driven Selection

Provider routing is governed by environment configuration (no hardcoded branches in the validation engine):

| Variable | Default | Purpose |
|---|---|---|
| `EXECUTION_PROVIDER` | `docker` | Primary active provider (`docker`, `modal`, or future enabled adapter) |
| `EXECUTION_FALLBACK_PROVIDER` | `""` (empty) | Optional fallback provider ID |
| `EXECUTION_PROVIDER_AUTO_SELECT` / `FF_PROVIDER_AUTO_SELECT` | `false` | Must be explicitly `true` before any automatic failover is allowed |

## Fail-Closed Default

When `auto_select=False` (default), an unavailable primary provider immediately raises `ProviderUnavailableError`. CodeDNA **never** silently switches to a paid provider or a weaker isolation tier.

## Critical Invariant: No Mid-Validation Cross-Provider Failover

Once a validation workflow has executed any case on `locked_provider_id` (`has_partial_execution=True`), `ExecutionProviderManager.select_provider()` refuses to fail over to a different provider and raises `ProviderFailoverUnsafeError`:

- **Why:** Mixing reference execution on Provider A with candidate execution on Provider B (or different CPU/libc/compiler environments) invalidates differential testing and timing comparisons.
- **Recovery:** The workflow transitions to `PARTIALLY_COMPLETED` or `INFRASTRUCTURE_FAILURE` via `verdict_integrity.py` and preserves any already-verified counterexamples. Re-execution starts cleanly on a single consistent provider.
