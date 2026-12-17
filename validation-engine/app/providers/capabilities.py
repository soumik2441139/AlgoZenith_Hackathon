"""Provider capability discovery and security isolation profile negotiation."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .errors import ErrorCategory, ProviderCapabilityError


class IsolationProfile(str, Enum):
    """Explicit security isolation levels — never silently downgraded."""

    DEDICATED_VM = "dedicated_vm"
    GVISOR = "gvisor"
    HARDENED_CONTAINER = "hardened_container"


_ISOLATION_RANK: dict[IsolationProfile, int] = {
    IsolationProfile.HARDENED_CONTAINER: 1,
    IsolationProfile.GVISOR: 2,
    IsolationProfile.DEDICATED_VM: 3,
}


@dataclass(frozen=True)
class ProviderCapabilities:
    batch_execution: bool = False
    persistent_filesystem: bool = False
    snapshot_support: bool = False
    warm_pools: bool = False
    vm_isolation: bool = False
    gvisor_isolation: bool = False
    network_isolation: bool = False
    resource_limits: bool = False
    region_selection: bool = False
    parallel_execution: bool = False
    cancellation: bool = False
    streaming_output: bool = False
    process_isolation: bool = False
    cost_estimation: bool = False
    isolation_profile: IsolationProfile = IsolationProfile.HARDENED_CONTAINER
    supported_runtimes: tuple[str, ...] = ("cpp17",)
    extra: dict[str, bool] = field(default_factory=dict)

    def satisfies_isolation(self, required: IsolationProfile) -> bool:
        return _ISOLATION_RANK[self.isolation_profile] >= _ISOLATION_RANK[required]


@dataclass(frozen=True)
class WorkloadRequirements:
    require_batch: bool = False
    require_network_isolation: bool = True
    require_process_isolation: bool = True
    require_resource_limits: bool = True
    min_isolation_profile: IsolationProfile = IsolationProfile.HARDENED_CONTAINER
    runtime_id: str = "cpp17"


def negotiate_capabilities(
    provider_id: str,
    caps: ProviderCapabilities,
    req: WorkloadRequirements,
) -> None:
    """Validate that a provider satisfies all mandatory workload and security requirements."""
    missing: list[str] = []
    if req.require_network_isolation and not caps.network_isolation:
        missing.append("network_isolation")
    if req.require_process_isolation and not caps.process_isolation:
        missing.append("process_isolation")
    if req.require_resource_limits and not caps.resource_limits:
        missing.append("resource_limits")
    if req.require_batch and not caps.batch_execution:
        missing.append("batch_execution")
    if req.runtime_id not in caps.supported_runtimes:
        missing.append(f"runtime:{req.runtime_id}")
    if not caps.satisfies_isolation(req.min_isolation_profile):
        missing.append(
            f"isolation_profile>={req.min_isolation_profile.value} (has {caps.isolation_profile.value})"
        )
    if missing:
        raise ProviderCapabilityError(
            f"Provider '{provider_id}' does not satisfy required capabilities: {', '.join(missing)}.",
            category=ErrorCategory.PROVIDER_UNAVAILABLE,
            provider_id=provider_id,
            retryable=False,
        )
