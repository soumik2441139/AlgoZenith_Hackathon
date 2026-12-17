"""ExecutionProviderRegistry & ExecutionProviderManager with capability negotiation and safe failover."""

from __future__ import annotations

import os
from typing import Any

from .base import ExecutionProvider
from .capabilities import WorkloadRequirements, negotiate_capabilities
from .errors import (
    DuplicateProviderError,
    ErrorCategory,
    ProviderFailoverUnsafeError,
    ProviderNotFoundError,
    ProviderUnavailableError,
)
from .models import ProviderInfo


class ExecutionProviderRegistry:
    """Pluggable registry for execution providers (no giant if/elif chains in core engine)."""

    def __init__(self) -> None:
        self._providers: dict[str, ExecutionProvider] = {}

    def register(self, provider: ExecutionProvider) -> None:
        pid = provider.provider_id.strip().lower()
        if not pid:
            raise ValueError("Provider must declare a non-empty provider_id.")
        if pid in self._providers:
            raise DuplicateProviderError(
                f"Execution provider '{pid}' is already registered.",
                provider_id=pid,
            )
        self._providers[pid] = provider

    def get(self, provider_id: str) -> ExecutionProvider:
        pid = provider_id.strip().lower()
        if pid not in self._providers:
            raise ProviderNotFoundError(
                f"Execution provider '{pid}' is not registered. Available: {sorted(self._providers)}",
                provider_id=pid,
            )
        return self._providers[pid]

    def list_ids(self) -> list[str]:
        return sorted(self._providers.keys())

    def discover_all(self) -> list[ProviderInfo]:
        infos: list[ProviderInfo] = []
        for pid in self.list_ids():
            p = self._providers[pid]
            infos.append(
                ProviderInfo(
                    provider_id=p.provider_id,
                    name=p.provider_name,
                    version=p.provider_version,
                    runtime_type=p.runtime_type,
                    capabilities=p.get_capabilities(),
                    health=p.health(),
                )
            )
        return infos


class ExecutionProviderManager:
    """Configuration-driven provider selection, capability negotiation, and safe failover guard."""

    def __init__(
        self,
        registry: ExecutionProviderRegistry,
        *,
        primary_provider_id: str | None = None,
        fallback_provider_id: str | None = None,
        auto_select: bool | None = None,
    ) -> None:
        self.registry = registry
        self.primary_provider_id = (
            primary_provider_id
            or os.getenv("EXECUTION_PROVIDER")
            or os.getenv("CODEDNA_EXECUTION_PROVIDER", "docker")
        ).strip().lower()
        self.fallback_provider_id = (
            fallback_provider_id
            if fallback_provider_id is not None
            else os.getenv("EXECUTION_FALLBACK_PROVIDER", "")
        ).strip().lower()
        if auto_select is None:
            self.auto_select = os.getenv("EXECUTION_PROVIDER_AUTO_SELECT", "false").strip().lower() in {"1", "true", "yes"}
        else:
            self.auto_select = bool(auto_select)

    def select_provider(
        self,
        *,
        requirements: WorkloadRequirements | None = None,
        preferred_provider_id: str | None = None,
        locked_provider_id: str | None = None,
        has_partial_execution: bool = False,
    ) -> ExecutionProvider:
        """Select and validate a provider for a workload.

        Critical failover invariant:
          If `has_partial_execution=True` and `locked_provider_id` is set, NEVER switch
          to a different provider mid-validation (would mix inconsistent environments).
        """
        req = requirements or WorkloadRequirements()
        target_id = (locked_provider_id or preferred_provider_id or self.primary_provider_id).strip().lower()

        primary = self.registry.get(target_id)
        negotiate_capabilities(primary.provider_id, primary.get_capabilities(), req)
        health = primary.health()
        if health.available:
            return primary

        if has_partial_execution and locked_provider_id:
            raise ProviderFailoverUnsafeError(
                f"Provider '{locked_provider_id}' became unavailable mid-validation. "
                "Refusing unsafe cross-provider failover; restart validation from a clean state.",
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                provider_id=locked_provider_id,
                retryable=True,
            )

        if self.auto_select and self.fallback_provider_id and self.fallback_provider_id != target_id:
            fb = self.registry.get(self.fallback_provider_id)
            negotiate_capabilities(fb.provider_id, fb.get_capabilities(), req)
            if fb.health().available:
                return fb

        raise ProviderUnavailableError(
            f"Execution provider '{target_id}' is unavailable ({health.status.value}: {health.message}).",
            category=ErrorCategory.PROVIDER_UNAVAILABLE,
            provider_id=target_id,
            retryable=True,
        )

    def normalized_status_payload(self) -> dict[str, Any]:
        """Return safe, credential-free provider registry status for backend `/api/v1/providers`."""
        providers = []
        for info in self.registry.discover_all():
            providers.append(
                {
                    "provider_id": info.provider_id,
                    "name": info.name,
                    "version": info.version,
                    "runtime_type": info.runtime_type,
                    "status": info.health.status.value,
                    "available": info.health.available,
                    "isolation_profile": info.capabilities.isolation_profile.value,
                    "batch_execution": info.capabilities.batch_execution,
                    "network_isolation": info.capabilities.network_isolation,
                    "process_isolation": info.capabilities.process_isolation,
                    "cost_estimation": info.capabilities.cost_estimation,
                    "cleanup_failures": info.health.cleanup_failures,
                }
            )
        return {
            "selected_provider": self.primary_provider_id,
            "fallback_provider": self.fallback_provider_id or None,
            "auto_select": self.auto_select,
            "providers": providers,
        }


def build_default_provider_manager() -> ExecutionProviderManager:
    """Construct the default provider registry with Docker, Modal, and Daytona adapters registered."""
    from .adapters.daytona.provider import DaytonaExecutionProvider
    from .adapters.docker.provider import DockerExecutionProvider
    from .adapters.modal.provider import ModalExecutionProvider

    reg = ExecutionProviderRegistry()
    reg.register(DockerExecutionProvider())
    reg.register(ModalExecutionProvider())
    reg.register(DaytonaExecutionProvider())
    return ExecutionProviderManager(reg)
