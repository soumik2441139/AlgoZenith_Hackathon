"""Single-source capability model for CodeDNA execution providers.

Orchestration, queue claiming, worker lifecycle, and service health logic MUST
make decisions from these declared capabilities rather than scattering hardcoded
provider name checks (`== "modal"`, `in {"modal", "daytona"}`) across the backend.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExecutionProviderDescriptor:
    """Authoritative runtime capability descriptor for an execution provider."""

    provider_id: str
    display_name: str
    requires_local_vm: bool
    supports_remote_execution: bool
    requires_consumer_dispatch: bool
    supports_batch_execution: bool
    supports_independent_sandbox: bool
    supports_compilation: bool
    supports_network_isolation: bool
    supports_usage_accounting: bool
    supports_cleanup: bool
    compile_timeout_cap_seconds: int


PROVIDER_CAPABILITIES: dict[str, ExecutionProviderDescriptor] = {
    "docker": ExecutionProviderDescriptor(
        provider_id="docker",
        display_name="Docker C++17 Sandbox",
        requires_local_vm=True,
        supports_remote_execution=False,
        requires_consumer_dispatch=False,
        supports_batch_execution=True,
        supports_independent_sandbox=True,
        supports_compilation=True,
        supports_network_isolation=True,
        supports_usage_accounting=False,
        supports_cleanup=True,
        compile_timeout_cap_seconds=15,
    ),
    "modal": ExecutionProviderDescriptor(
        provider_id="modal",
        display_name="Modal gVisor Sandboxes",
        requires_local_vm=False,
        supports_remote_execution=True,
        requires_consumer_dispatch=True,
        supports_batch_execution=True,
        supports_independent_sandbox=True,
        supports_compilation=True,
        supports_network_isolation=True,
        supports_usage_accounting=True,
        supports_cleanup=True,
        compile_timeout_cap_seconds=30,
    ),
    "daytona": ExecutionProviderDescriptor(
        provider_id="daytona",
        display_name="Daytona Isolated Sandboxes",
        requires_local_vm=False,
        supports_remote_execution=True,
        requires_consumer_dispatch=True,
        supports_batch_execution=True,
        supports_independent_sandbox=True,
        supports_compilation=True,
        supports_network_isolation=True,
        supports_usage_accounting=True,
        supports_cleanup=True,
        compile_timeout_cap_seconds=30,
    ),
}


def normalize_provider_id(provider_id: str | None, default: str = "docker") -> str:
    raw = (provider_id or default).strip().lower()
    return raw or default


def get_provider_capabilities(provider_id: str | None) -> ExecutionProviderDescriptor:
    """Return declared capabilities for `provider_id`, failing closed on unknown providers."""
    pid = normalize_provider_id(provider_id)
    descriptor = PROVIDER_CAPABILITIES.get(pid)
    if descriptor is None:
        raise ValueError(
            f"Unsupported execution provider '{pid}'. Registered providers: {sorted(PROVIDER_CAPABILITIES)}"
        )
    return descriptor


def is_remote_execution_provider(provider_id: str | None) -> bool:
    """True when the provider executes remotely without requiring a local Azure worker VM."""
    pid = normalize_provider_id(provider_id)
    descriptor = PROVIDER_CAPABILITIES.get(pid)
    return bool(descriptor and descriptor.supports_remote_execution and not descriptor.requires_local_vm)


def requires_consumer_dispatch(provider_id: str | None) -> bool:
    """True when queued jobs require an asynchronous cloud consumer trigger (e.g. ACA Job / QStash)."""
    pid = normalize_provider_id(provider_id)
    descriptor = PROVIDER_CAPABILITIES.get(pid)
    return bool(descriptor and descriptor.requires_consumer_dispatch)


def requires_local_vm(provider_id: str | None) -> bool:
    """True when the provider requires a dedicated local/VM Docker host."""
    pid = normalize_provider_id(provider_id)
    descriptor = PROVIDER_CAPABILITIES.get(pid)
    if descriptor is None:
        return True
    return descriptor.requires_local_vm
