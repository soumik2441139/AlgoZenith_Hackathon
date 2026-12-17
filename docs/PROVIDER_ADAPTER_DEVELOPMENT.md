# Provider Adapter Development Guide

## Step-by-Step: Adding `ProviderX`

Adding a new sandbox provider requires **zero edits** to the validation engine, backend business logic, or frontend.

### 1. Create the Adapter Package

```
validation-engine/app/providers/adapters/provider_x/
  ├── __init__.py
  └── provider.py
```

### 2. Implement `ExecutionProvider`

```python
from __future__ import annotations

import os
import time
from ...batch_protocol import BatchCaseInput
from ..capabilities import IsolationProfile, ProviderCapabilities
from ..errors import ErrorCategory, ProviderConfigurationError
from ..models import (
    NormalizedBatchResult,
    NormalizedCaseResult,
    NormalizedCompileResult,
    ProviderHealth,
    ProviderHealthStatus,
    ProviderUsageRecord,
    SandboxConfig,
    SandboxSession,
)


class ProviderXExecutionProvider:
    provider_id = "provider_x"
    provider_name = "ProviderX Sandboxes"
    provider_version = "1.0.0"
    runtime_type = "microvm"

    def __init__(self) -> None:
        self._api_key = os.getenv("PROVIDER_X_API_KEY", "").strip()
        self._enabled = os.getenv("PROVIDER_X_ENABLED", "false").lower() == "true"

    def health(self) -> ProviderHealth:
        if not (self._enabled and self._api_key):
            return ProviderHealth(
                provider_id=self.provider_id,
                status=ProviderHealthStatus.NOT_CONFIGURED,
                available=False,
                runtime_type=self.runtime_type,
                identity="provider-x-unconfigured",
                message="Set PROVIDER_X_ENABLED=true and PROVIDER_X_API_KEY.",
            )
        return ProviderHealth(
            provider_id=self.provider_id,
            status=ProviderHealthStatus.OK,
            available=True,
            runtime_type=self.runtime_type,
            identity="provider-x-ready",
            message="ProviderX ready.",
        )

    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            batch_execution=True,
            network_isolation=True,
            process_isolation=True,
            resource_limits=True,
            isolation_profile=IsolationProfile.DEDICATED_VM,
            supported_runtimes=("cpp17",),
        )

    def compile_and_run_batch(
        self,
        *,
        config: SandboxConfig,
        source: str,
        cases: list[BatchCaseInput],
        compile_timeout: float,
        run_timeout: float,
    ) -> tuple[SandboxSession, NormalizedBatchResult, ProviderUsageRecord]:
        if not (self._enabled and self._api_key):
            raise ProviderConfigurationError(
                "ProviderX is not configured.",
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                provider_id=self.provider_id,
                retryable=False,
            )
        # 1. Start isolated sandbox with network disabled & immutable image digest
        # 2. Compile once inside sandbox with compile_timeout
        # 3. Execute each case in an isolated child process with run_timeout & output caps
        # 4. Terminate sandbox in a `finally:` block and record ProviderUsageRecord
        raise NotImplementedError

    def compile_only(self, *, config: SandboxConfig, source: str, compile_timeout: float):
        return self.compile_and_run_batch(
            config=config, source=source, cases=[], compile_timeout=compile_timeout, run_timeout=1.0
        )

    def terminate_sandbox(self, session: SandboxSession) -> bool:
        return True
```

### 3. Register in `build_default_provider_manager()`

Register the adapter in `validation-engine/app/providers/registry.py` and add offline contract tests in `validation-engine/tests/test_provider_architecture.py` verifying:
- `isinstance(provider, ExecutionProvider)`
- Fail-closed behavior when unconfigured
- Capability negotiation & isolation profile enforcement
- Bounded stdout/stderr & guaranteed sandbox termination
