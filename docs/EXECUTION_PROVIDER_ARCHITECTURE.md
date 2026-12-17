# CodeDNA Execution Provider Architecture

## Purpose

CodeDNA separates **validation domain logic** (test generation, differential comparison, counterexample shrinking, mutation evaluation, and verdict integrity) from **sandbox execution infrastructure** (Docker, Modal gVisor, Daytona, or future providers).

Any compatible sandbox provider can be integrated as a self-contained adapter under `validation-engine/app/providers/adapters/<provider_id>/` without modifying:
- `validation-engine/app/engine.py`
- Backend business logic or PostgreSQL persistence
- REST API contracts (`schema_version = "1.0.0"`)
- Frontend workspaces

## Layered Architecture

```
Backend API / Async Worker
  └─ ValidationEngine (domain logic + verdict_integrity.py + runtimes.py)
       └─ ExecutionProviderManager (routing, capability negotiation, failover guard)
            └─ ExecutionProviderRegistry (pluggable adapter lookup)
                 ├─ DockerExecutionProvider (default local/VM hardened container)
                 ├─ ModalExecutionProvider (serverless gVisor sandbox)
                 └─ DaytonaExecutionProvider (optional foundation, disabled by default)
```

## Core Components

| Module | Responsibility |
|---|---|
| `validation-engine/app/providers/base.py` | `ExecutionProvider` Protocol contract |
| `validation-engine/app/providers/models.py` | Normalized session, compile, case, batch, health, usage & replay models |
| `validation-engine/app/providers/capabilities.py` | `IsolationProfile`, `ProviderCapabilities`, `WorkloadRequirements`, `negotiate_capabilities()` |
| `validation-engine/app/providers/errors.py` | 18-category normalized error taxonomy & typed exceptions |
| `validation-engine/app/providers/registry.py` | `ExecutionProviderRegistry`, `ExecutionProviderManager`, `build_default_provider_manager()` |
| `validation-engine/app/verdict_integrity.py` | 10-outcome `CaseOutcomeV2`, 6-state `AggregateVerdictV2`, partial recovery |
| `validation-engine/app/compile_cache.py` | Optional tenant-scoped immutable ELF cache (`FF_COMPILE_CACHE=false` default) |
| `validation-engine/app/runtimes.py` | `LanguageToolchain` abstraction (`cpp17` active) |

## Architectural Invariants

1. **Zero provider lock-in**: No provider SDK imports outside its own adapter package.
2. **Fail-closed defaults**: Unconfigured or disabled providers raise `ProviderConfigurationError` / `ProviderCapabilityError` instead of silently falling back to a billable provider.
3. **No silent security downgrades**: Isolation profiles (`hardened_container` < `gvisor` < `dedicated_vm`) are negotiated explicitly before execution.
4. **Honest verdicts**: Infrastructure failures, timeouts, and partial executions are never reported as `VERIFIED_CORRECT`.
