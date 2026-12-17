"""Daytona execution provider adapter (architectural foundation — disabled by default).

Prepares Daytona as a future interchangeable sandbox provider without introducing paid
infrastructure or fabricating SDK calls. Fails closed with `ProviderConfigurationError`
or `ProviderCapabilityError` until Daytona SDK credentials and live transport are explicitly enabled.
"""

from __future__ import annotations

import os

from ....batch_protocol import BatchCaseInput
from ...capabilities import IsolationProfile, ProviderCapabilities
from ...errors import ErrorCategory, ProviderCapabilityError, ProviderConfigurationError
from ...models import (
    NormalizedBatchResult,
    NormalizedCaseResult,
    NormalizedCompileResult,
    ProviderHealth,
    ProviderHealthStatus,
    ProviderUsageRecord,
    SandboxConfig,
    SandboxSession,
)


class DaytonaExecutionProvider:
    """Interchangeable Daytona sandbox adapter (fail-closed until configured and enabled)."""

    provider_id = "daytona"
    provider_name = "Daytona Sandboxes"
    provider_version = "0.1.0-foundation"
    runtime_type = "sandbox_vm_container"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        server_url: str | None = None,
        enabled: bool | None = None,
    ) -> None:
        self._api_key = (api_key if api_key is not None else os.getenv("DAYTONA_API_KEY", "")).strip()
        self._server_url = (server_url if server_url is not None else os.getenv("DAYTONA_SERVER_URL", "")).strip()
        if enabled is None:
            self._enabled = os.getenv("DAYTONA_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
        else:
            self._enabled = bool(enabled)

    def _is_configured(self) -> bool:
        return self._enabled and bool(self._api_key) and bool(self._server_url)

    def health(self) -> ProviderHealth:
        if not self._is_configured():
            return ProviderHealth(
                provider_id=self.provider_id,
                status=ProviderHealthStatus.NOT_CONFIGURED,
                available=False,
                runtime_type=self.runtime_type,
                identity="daytona-not-configured",
                message="Daytona adapter is disabled or missing DAYTONA_API_KEY / DAYTONA_SERVER_URL.",
            )
        return ProviderHealth(
            provider_id=self.provider_id,
            status=ProviderHealthStatus.UNAVAILABLE,
            available=False,
            runtime_type=self.runtime_type,
            identity="daytona-adapter-foundation",
            message="Daytona live SDK execution transport is not yet activated; requires owner authorization.",
        )

    def get_capabilities(self) -> ProviderCapabilities:
        # Honest declaration: capabilities will be flipped to True only once verified against live SDK.
        return ProviderCapabilities(
            batch_execution=False,
            persistent_filesystem=True,
            snapshot_support=True,
            warm_pools=False,
            vm_isolation=False,
            gvisor_isolation=False,
            network_isolation=True,
            resource_limits=True,
            region_selection=False,
            parallel_execution=True,
            cancellation=True,
            streaming_output=False,
            process_isolation=True,
            cost_estimation=False,
            isolation_profile=IsolationProfile.HARDENED_CONTAINER,
            supported_runtimes=("cpp17",),
        )

    def _fail_closed(self, operation: str) -> None:
        if not self._is_configured():
            raise ProviderConfigurationError(
                f"Daytona provider is not configured/enabled for '{operation}'. Set DAYTONA_ENABLED=true, "
                "DAYTONA_API_KEY, and DAYTONA_SERVER_URL.",
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                provider_id=self.provider_id,
                retryable=False,
            )
        raise ProviderCapabilityError(
            f"Daytona adapter live execution for '{operation}' is not yet activated. "
            "Do not silently fall back to another provider.",
            category=ErrorCategory.PROVIDER_UNAVAILABLE,
            provider_id=self.provider_id,
            retryable=False,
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
        self._fail_closed("compile_and_run_batch")
        raise AssertionError("unreachable")

    def compile_single(self, *, config: SandboxConfig, source: str, timeout: float) -> NormalizedCompileResult:
        self._fail_closed("compile_single")
        raise AssertionError("unreachable")

    def run_single(
        self,
        *,
        config: SandboxConfig,
        artifact: bytes,
        testcase_id: str,
        stdin: str,
        timeout: float,
    ) -> NormalizedCaseResult:
        self._fail_closed("run_single")
        raise AssertionError("unreachable")

    def cancel(self, sandbox: SandboxSession) -> bool:
        self._fail_closed("cancel")
        return False

    def cleanup(self, sandbox: SandboxSession) -> None:
        sandbox.cleanup_status = "skipped_unconfigured"
