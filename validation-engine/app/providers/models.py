"""Normalized, provider-independent execution contract models for CodeDNA V2."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from .capabilities import ProviderCapabilities


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProviderHealthStatus(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    PAUSED = "paused"
    UNAVAILABLE = "unavailable"
    NOT_CONFIGURED = "not_configured"


class SandboxLifecycleState(str, Enum):
    CREATING = "creating"
    READY = "ready"
    RUNNING = "running"
    TERMINATED = "terminated"
    CLEANUP_FAILED = "cleanup_failed"


class NormalizedExecutionStatus(str, Enum):
    OK = "ok"
    COMPILE_ERROR = "compile_error"
    RUNTIME_ERROR = "runtime_error"
    TIMEOUT = "timeout"
    MEMORY_LIMIT = "memory_limit"
    OUTPUT_LIMIT = "output_limit"
    INFRASTRUCTURE_ERROR = "infrastructure_error"
    CANCELLED = "cancelled"


class ResourceProfileName(str, Enum):
    LIGHTWEIGHT = "lightweight"
    STANDARD = "standard"
    STRESS = "stress"


@dataclass(frozen=True)
class ResourceProfile:
    name: ResourceProfileName
    cpu_cores: float
    compile_memory_mib: int
    run_memory_mib: int
    compile_timeout_s: float
    run_timeout_s: float
    output_limit_bytes: int
    max_batch_cases: int
    max_concurrency: int


RESOURCE_PROFILES: dict[ResourceProfileName, ResourceProfile] = {
    ResourceProfileName.LIGHTWEIGHT: ResourceProfile(
        name=ResourceProfileName.LIGHTWEIGHT,
        cpu_cores=0.5,
        compile_memory_mib=256,
        run_memory_mib=128,
        compile_timeout_s=15.0,
        run_timeout_s=2.0,
        output_limit_bytes=16384,
        max_batch_cases=16,
        max_concurrency=2,
    ),
    ResourceProfileName.STANDARD: ResourceProfile(
        name=ResourceProfileName.STANDARD,
        cpu_cores=1.0,
        compile_memory_mib=512,
        run_memory_mib=128,
        compile_timeout_s=30.0,
        run_timeout_s=4.0,
        output_limit_bytes=16384,
        max_batch_cases=32,
        max_concurrency=2,
    ),
    ResourceProfileName.STRESS: ResourceProfile(
        name=ResourceProfileName.STRESS,
        cpu_cores=1.0,
        compile_memory_mib=512,
        run_memory_mib=256,
        compile_timeout_s=30.0,
        run_timeout_s=6.0,
        output_limit_bytes=16384,
        max_batch_cases=64,
        max_concurrency=2,
    ),
}


@dataclass(frozen=True)
class ProviderHealth:
    provider_id: str
    status: ProviderHealthStatus
    available: bool
    runtime_type: str
    identity: str
    message: str = ""
    cleanup_failures: int = 0
    checked_at: str = field(default_factory=_utcnow_iso)


@dataclass(frozen=True)
class ProviderInfo:
    provider_id: str
    name: str
    version: str
    runtime_type: str
    capabilities: ProviderCapabilities
    health: ProviderHealth


@dataclass(frozen=True)
class SandboxConfig:
    job_id: str
    role: str  # reference | candidate | mutant
    runtime_id: str = "cpp17"
    resource_profile: ResourceProfileName = ResourceProfileName.STANDARD
    workflow_deadline: float | None = None


@dataclass
class SandboxSession:
    sandbox_id: str
    provider_id: str
    role: str
    runtime_type: str
    state: SandboxLifecycleState = SandboxLifecycleState.READY
    created_at: str = field(default_factory=_utcnow_iso)
    startup_ms: int = 0
    cleanup_status: str = "pending"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class NormalizedCompileResult:
    status: NormalizedExecutionStatus
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    artifact: bytes | None = None
    diagnostics: str = ""


@dataclass(frozen=True)
class NormalizedCaseResult:
    testcase_id: str
    status: NormalizedExecutionStatus
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    memory_kb: int | None = None
    timed_out: bool = False
    resource_limited: bool = False


@dataclass(frozen=True)
class NormalizedBatchResult:
    batch_id: str
    provider_id: str
    sandbox_id: str
    compile_result: NormalizedCompileResult
    case_results: list[NormalizedCaseResult] = field(default_factory=list)
    total_tests: int = 0
    completed_tests: int = 0
    failed_tests: int = 0
    inconclusive_tests: int = 0
    total_duration_ms: int = 0
    timings: dict[str, float] = field(default_factory=dict)
    diagnostics: str = ""


@dataclass(frozen=True)
class ProviderUsageRecord:
    provider_id: str
    job_id: str
    sandbox_id: str
    execution_id: str
    duration_seconds: float
    reserved_usd: float | None = None
    actual_usd: float | None = None
    settlement_status: str = "unavailable"  # reserved | settled | released | unavailable
    cleanup_status: str = "ok"  # ok | failed | pending
    cost_estimation_available: bool = False


@dataclass(frozen=True)
class ExecutionReplayRecord:
    """Deterministic execution context persisted for exact failure replay."""

    problem_id: str
    problem_version: str
    submission_source_sha256: str
    reference_source_sha256: str
    seed: int
    testcase_ids: list[str]
    strategies: list[str]
    language: str
    compiler_version: str
    compiler_flags: list[str]
    runtime_image_version: str
    execution_provider_id: str
    validation_profile: str
    resource_profile: str
    verdict: str
    original_counterexample: str | None = None
    expected_output: str | None = None
    actual_output: str | None = None
