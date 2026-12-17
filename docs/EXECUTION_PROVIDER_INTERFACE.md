# Execution Provider Interface Specification

## Protocol Definition

All sandbox execution providers implement `ExecutionProvider` in `validation-engine/app/providers/base.py`:

```python
@runtime_checkable
class ExecutionProvider(Protocol):
    provider_id: str
    provider_name: str
    provider_version: str
    runtime_type: str

    def health(self) -> ProviderHealth: ...
    def get_capabilities(self) -> ProviderCapabilities: ...

    def compile_and_run_batch(
        self,
        *,
        config: SandboxConfig,
        source: str,
        cases: list[BatchCaseInput],
        compile_timeout: float,
        run_timeout: float,
    ) -> tuple[SandboxSession, NormalizedBatchResult, ProviderUsageRecord]: ...

    def compile_only(
        self,
        *,
        config: SandboxConfig,
        source: str,
        compile_timeout: float,
    ) -> tuple[SandboxSession, NormalizedBatchResult, ProviderUsageRecord]: ...

    def terminate_sandbox(self, session: SandboxSession) -> bool: ...
```

## Normalized Data Contracts

- **`SandboxConfig`**: Role (`reference` | `candidate` | `mutant`), `ResourceProfile` (`lightweight` | `standard` | `stress`), immutable image digest, memory/CPU/PID caps, network disabled flag.
- **`SandboxSession`**: Provider-scoped `session_id`, monotonic creation timestamp, termination flag.
- **`NormalizedCompileResult`**: `ok`, `compile_time_ms`, bounded stderr/diagnostics, optional artifact metadata.
- **`NormalizedCaseResult`**: `case_id`, normalized `status` (`ok`, `timeout`, `runtime_error`, `infrastructure_error`), `exit_code`, bounded `stdout`/`stderr`, `runtime_ms`.
- **`NormalizedBatchResult`**: Single `compile_result` paired with ordered `case_results`.
- **`ProviderUsageRecord`**: Startup, compile, execution, and teardown durations (ms) plus conservative `estimated_cost_usd`.

## Normalized Error Taxonomy (`errors.py`)

Adapters must translate provider-specific exceptions into `ExecutionProviderError` subclasses tagged with one of the 18 canonical `ErrorCategory` values (`PROVIDER_UNAVAILABLE`, `SANDBOX_STARTUP_TIMEOUT`, `COMPILATION_TIMEOUT`, `EXECUTION_TIMEOUT`, `MEMORY_LIMIT_EXCEEDED`, `OUTPUT_LIMIT_EXCEEDED`, `BUDGET_EXHAUSTED`, `SANDBOX_TERMINATION_FAILED`, etc.).
