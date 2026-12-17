"""Universal ExecutionProvider Protocol for CodeDNA V2."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..batch_protocol import BatchCaseInput
from .capabilities import ProviderCapabilities
from .models import (
    NormalizedBatchResult,
    NormalizedCompileResult,
    NormalizedCaseResult,
    ProviderHealth,
    ProviderUsageRecord,
    SandboxConfig,
    SandboxSession,
)


@runtime_checkable
class ExecutionProvider(Protocol):
    """Provider-independent execution contract implemented by Modal, Docker, Daytona, and future adapters."""

    provider_id: str
    provider_name: str
    provider_version: str
    runtime_type: str

    def health(self) -> ProviderHealth:
        """Inspect provider readiness without executing untrusted user code."""
        ...

    def get_capabilities(self) -> ProviderCapabilities:
        """Declare exact supported execution and security isolation capabilities."""
        ...

    def compile_and_run_batch(
        self,
        *,
        config: SandboxConfig,
        source: str,
        cases: list[BatchCaseInput],
        compile_timeout: float,
        run_timeout: float,
    ) -> tuple[SandboxSession, NormalizedBatchResult, ProviderUsageRecord]:
        """Create an isolated sandbox, compile once, run each testcase in a fresh child process, and clean up."""
        ...

    def compile_single(
        self,
        *,
        config: SandboxConfig,
        source: str,
        timeout: float,
    ) -> NormalizedCompileResult:
        """Compatibility fallback for single compilation."""
        ...

    def run_single(
        self,
        *,
        config: SandboxConfig,
        artifact: bytes,
        testcase_id: str,
        stdin: str,
        timeout: float,
    ) -> NormalizedCaseResult:
        """Compatibility fallback for single execution."""
        ...

    def cancel(self, sandbox: SandboxSession) -> bool:
        """Best-effort cancellation of an active sandbox execution."""
        ...

    def cleanup(self, sandbox: SandboxSession) -> None:
        """Unconditionally release sandbox resources and update cleanup_status."""
        ...
