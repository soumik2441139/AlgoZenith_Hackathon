"""Comprehensive offline test suite for CodeDNA V2 Provider-Agnostic Execution Architecture,
Validation Integrity & Partial Recovery, Safe Compilation Cache, and Language Toolchain.

All tests are 100% offline (zero Docker, Modal, Daytona, or network calls).
"""

from __future__ import annotations

import time
import pytest

from app.batch_protocol import BatchCaseInput
from app.compile_cache import CacheKeySpec, SafeCompilationCache, compute_compile_cache_key
from app.providers.adapters.daytona.provider import DaytonaExecutionProvider
from app.providers.base import ExecutionProvider
from app.providers.capabilities import (
    IsolationProfile,
    ProviderCapabilities,
    WorkloadRequirements,
    negotiate_capabilities,
)
from app.providers.errors import (
    DuplicateProviderError,
    ErrorCategory,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderFailoverUnsafeError,
    ProviderNotFoundError,
    ProviderUnavailableError,
)
from app.providers.models import (
    NormalizedBatchResult,
    NormalizedCaseResult,
    NormalizedCompileResult,
    ProviderHealth,
    ProviderHealthStatus,
    ProviderUsageRecord,
    ResourceProfileName,
    SandboxConfig,
    SandboxSession,
)
from app.providers.registry import ExecutionProviderManager, ExecutionProviderRegistry
from app.runtimes import CPP17_TOOLCHAIN, get_toolchain
from app.verdict_integrity import (
    AggregateVerdictV2,
    CaseOutcomeV2,
    aggregate_validation_verdict,
    classify_case_outcome,
    select_resumable_cases,
)


class _StubProvider:
    """Offline mock provider conforming to the ExecutionProvider protocol."""

    def __init__(
        self,
        provider_id: str,
        *,
        available: bool = True,
        isolation_profile: IsolationProfile = IsolationProfile.GVISOR,
        batch_execution: bool = True,
        network_isolation: bool = True,
    ) -> None:
        self.provider_id = provider_id
        self.provider_name = f"Stub {provider_id}"
        self.provider_version = "1.0.0-stub"
        self.runtime_type = "stub"
        self._available = available
        self._isolation_profile = isolation_profile
        self._batch_execution = batch_execution
        self._network_isolation = network_isolation

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            provider_id=self.provider_id,
            status=ProviderHealthStatus.HEALTHY if self._available else ProviderHealthStatus.UNAVAILABLE,
            available=self._available,
            runtime_type=self.runtime_type,
            identity=f"{self.provider_id}-stub",
            message="ok" if self._available else "stub unavailable",
        )

    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            batch_execution=self._batch_execution,
            network_isolation=self._network_isolation,
            process_isolation=True,
            resource_limits=True,
            isolation_profile=self._isolation_profile,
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
        session = SandboxSession(
            session_id="stub-sess-1",
            provider_id=self.provider_id,
            role=config.role,
            created_at_mono=time.monotonic(),
            terminated=True,
        )
        compile_res = NormalizedCompileResult(ok=True, compile_time_ms=10.0)
        case_results = [
            NormalizedCaseResult(case_id=c.case_id, status="ok", exit_code=0, stdout="42\n", runtime_ms=1.0)
            for c in cases
        ]
        batch = NormalizedBatchResult(compile_result=compile_res, case_results=case_results)
        usage = ProviderUsageRecord(
            provider_id=self.provider_id,
            role=config.role,
            startup_ms=5.0,
            compile_ms=10.0,
            execution_ms=1.0,
            teardown_ms=2.0,
            estimated_cost_usd=0.0,
        )
        return session, batch, usage

    def compile_single(self, *, config: SandboxConfig, source: str, timeout: float) -> NormalizedCompileResult:
        return NormalizedCompileResult(ok=True, compile_time_ms=10.0)

    def run_single(
        self,
        *,
        config: SandboxConfig,
        artifact: bytes,
        testcase_id: str,
        stdin: str,
        timeout: float,
    ) -> NormalizedCaseResult:
        return NormalizedCaseResult(case_id=testcase_id, status="ok", exit_code=0, stdout="42\n", runtime_ms=1.0)

    def cancel(self, sandbox: SandboxSession) -> bool:
        return True

    def cleanup(self, sandbox: SandboxSession) -> None:
        return None


# ---------------------------------------------------------------------------
# 1. Registry, Protocol & Capability Negotiation
# ---------------------------------------------------------------------------


def test_registry_register_get_duplicate_and_not_found():
    registry = ExecutionProviderRegistry()
    stub = _StubProvider("stub-a")
    assert isinstance(stub, ExecutionProvider)

    registry.register(stub)
    assert registry.list_ids() == ["stub-a"]
    assert registry.get("STUB-A") is stub

    with pytest.raises(DuplicateProviderError):
        registry.register(_StubProvider("stub-a"))

    with pytest.raises(ProviderNotFoundError):
        registry.get("nonexistent")


def test_capability_negotiation_blocks_isolation_downgrade():
    weak_caps = ProviderCapabilities(
        batch_execution=True,
        network_isolation=True,
        process_isolation=True,
        resource_limits=True,
        isolation_profile=IsolationProfile.HARDENED_CONTAINER,
        supported_runtimes=("cpp17",),
    )
    req = WorkloadRequirements(
        require_batch=True,
        min_isolation_profile=IsolationProfile.GVISOR,
    )
    with pytest.raises(ProviderCapabilityError) as exc_info:
        negotiate_capabilities("weak", weak_caps, req)
    assert "isolation_profile>=gvisor" in str(exc_info.value)


def test_capability_negotiation_rejects_missing_network_isolation():
    unsafe_caps = ProviderCapabilities(
        batch_execution=True,
        network_isolation=False,
        process_isolation=True,
        resource_limits=True,
        isolation_profile=IsolationProfile.GVISOR,
    )
    with pytest.raises(ProviderCapabilityError):
        negotiate_capabilities("unsafe", unsafe_caps, WorkloadRequirements(require_network_isolation=True))


# ---------------------------------------------------------------------------
# 2. Safe Failover Guard (No Cross-Provider Mixing Mid-Validation)
# ---------------------------------------------------------------------------


def test_manager_allows_clean_pre_execution_failover_when_auto_select_enabled():
    registry = ExecutionProviderRegistry()
    registry.register(_StubProvider("primary", available=False))
    registry.register(_StubProvider("fallback", available=True))

    manager = ExecutionProviderManager(
        registry,
        primary_provider_id="primary",
        fallback_provider_id="fallback",
        auto_select=True,
    )
    chosen = manager.select_provider(has_partial_execution=False)
    assert chosen.provider_id == "fallback"


def test_manager_blocks_mid_validation_failover_to_prevent_inconsistent_environment():
    registry = ExecutionProviderRegistry()
    registry.register(_StubProvider("primary", available=False))
    registry.register(_StubProvider("fallback", available=True))

    manager = ExecutionProviderManager(
        registry,
        primary_provider_id="primary",
        fallback_provider_id="fallback",
        auto_select=True,
    )
    with pytest.raises(ProviderFailoverUnsafeError):
        manager.select_provider(
            locked_provider_id="primary",
            has_partial_execution=True,
        )


def test_manager_fails_closed_when_auto_select_disabled():
    registry = ExecutionProviderRegistry()
    registry.register(_StubProvider("primary", available=False))
    registry.register(_StubProvider("fallback", available=True))

    manager = ExecutionProviderManager(
        registry,
        primary_provider_id="primary",
        fallback_provider_id="fallback",
        auto_select=False,
    )
    with pytest.raises(ProviderUnavailableError):
        manager.select_provider()


# ---------------------------------------------------------------------------
# 3. Daytona Optional Adapter (Fail-Closed Foundation)
# ---------------------------------------------------------------------------


def test_daytona_adapter_disabled_by_default_and_fails_closed():
    provider = DaytonaExecutionProvider(api_key="", server_url="", enabled=False)
    health = provider.health()
    assert health.available is False
    assert health.status == ProviderHealthStatus.NOT_CONFIGURED

    cfg = SandboxConfig(job_id="job-daytona-1", role="candidate", resource_profile=ResourceProfileName.STANDARD)
    with pytest.raises(ProviderConfigurationError):
        provider.compile_and_run_batch(
            config=cfg,
            source="int main() { return 0; }",
            cases=[],
            compile_timeout=10.0,
            run_timeout=2.0,
        )


def test_daytona_adapter_with_credentials_and_missing_sdk_fails_closed(monkeypatch):
    import app.providers.adapters.daytona.provider as daytona_mod

    monkeypatch.setattr(daytona_mod, "_sdk_available", lambda: False)
    provider = DaytonaExecutionProvider(
        api_key="test-key",
        server_url="https://daytona.example.internal",
        enabled=True,
    )
    health = provider.health()
    assert health.available is False
    assert health.status == ProviderHealthStatus.UNAVAILABLE

    cfg = SandboxConfig(job_id="job-daytona-1", role="candidate", resource_profile=ResourceProfileName.STANDARD)
    with pytest.raises(ProviderCapabilityError):
        provider.compile_and_run_batch(
            config=cfg,
            source="int main() { return 0; }",
            cases=[],
            compile_timeout=10.0,
            run_timeout=2.0,
        )


def test_daytona_adapter_batch_isolation_cleanup_and_spend_guard(tmp_path):
    from types import SimpleNamespace
    from app.providers.adapters.daytona.provider import DaytonaSandboxRunner
    from app.providers.models import NormalizedExecutionStatus

    captured_create: list[dict] = []
    captured_exec_envs: list[dict] = []
    deleted_ids: list[str] = []

    class _FakeFS:
        def __init__(self):
            self.files = {}

        def write_bytes(self, path, data):
            self.files[path] = data

    class _FakeSandbox:
        def __init__(self, sid):
            self.id = sid
            self.fs = _FakeFS()

        def exec(self, command=None, *, argv=None, env=None, **_kwargs):
            captured_exec_envs.append(dict(env or {}))
            if argv and argv[0] == "g++":
                return SimpleNamespace(exit_code=0, stdout="", stderr="")
            if command and "case_1" in command:
                return SimpleNamespace(exit_code=124, stdout="", stderr="timeout")
            return SimpleNamespace(exit_code=0, stdout="42\n", stderr="")

        def delete(self, **_kwargs):
            deleted_ids.append(self.id)

    class _FakeClient:
        def __init__(self):
            self.v2 = self

        def create(self, image, **kwargs):
            captured_create.append({"image": image, **kwargs})
            return _FakeSandbox("sb-daytona-test-1")

        def close(self):
            pass

    provider = DaytonaExecutionProvider(
        api_key="secret-should-never-leak",
        server_url="https://app.daytona.io/api",
        enabled=True,
        max_monthly_usd=0.50,
        client_factory=_FakeClient,
    )
    assert provider.health().available is True
    assert provider.health().status == ProviderHealthStatus.HEALTHY
    assert "secret-should-never-leak" not in provider.health().message

    runner = DaytonaSandboxRunner(provider)
    report = runner.compile_and_run_batch(
        source="#include <iostream>\nint main(){std::cout<<42<<std::endl;}",
        cases=[
            BatchCaseInput(case_id="t1", stdin="1\n", timeout_seconds=2.0),
            BatchCaseInput(case_id="t2", stdin="2\n", timeout_seconds=2.0),
        ],
        compile_timeout=15.0,
        run_timeout=2.0,
        role="candidate",
    )
    assert report.compile_result.status == "ok"
    assert report.case_results[0].status == "ok"
    assert report.case_results[0].stdout == "42\n"
    assert report.case_results[1].status == "timeout"

    # Security & isolation invariants
    assert len(captured_create) == 1
    assert captured_create[0]["env"] == {}
    assert captured_create[0]["persistent"] is False
    net_policy = captured_create[0]["network_policy"]
    assert getattr(net_policy, "block_all", None) is True or (isinstance(net_policy, dict) and net_policy.get("block_all") is True)
    assert all(e == {} for e in captured_exec_envs)
    assert deleted_ids == ["sb-daytona-test-1"]
    assert provider.cleanup_failures == 0
    assert provider._spend_guard.snapshot()["spent_usd"] > 0.0


# ---------------------------------------------------------------------------
# 4. Safe Compilation Cache (Tenant Isolation + ELF Poisoning Guard)
# ---------------------------------------------------------------------------


def test_compile_cache_disabled_by_default():
    cache = SafeCompilationCache(enabled=False)
    spec = CacheKeySpec(
        tenant_scope="user-1",
        source_code="int main() { return 0; }",
        language="cpp17",
        compiler_version="g++ 13",
        compiler_flags=("-O2", "-std=c++17"),
        target_arch="x86_64",
        runtime_image_digest="sha256:abc",
    )
    assert cache.put(spec, b"\x7fELFdummy") is False
    assert cache.get(spec) is None


def test_compile_cache_enforces_tenant_isolation_and_elf_magic():
    cache = SafeCompilationCache(enabled=True, max_entries=8)
    spec_a = CacheKeySpec(
        tenant_scope="user-a",
        source_code="int main() { return 0; }",
        language="cpp17",
        compiler_version="g++ 13",
        compiler_flags=("-O2",),
        target_arch="x86_64",
        runtime_image_digest="sha256:digest1",
    )
    spec_b = CacheKeySpec(
        tenant_scope="user-b",
        source_code="int main() { return 0; }",
        language="cpp17",
        compiler_version="g++ 13",
        compiler_flags=("-O2",),
        target_arch="x86_64",
        runtime_image_digest="sha256:digest1",
    )
    assert compute_compile_cache_key(spec_a) != compute_compile_cache_key(spec_b)

    # Non-ELF payload must be rejected
    assert cache.put(spec_a, b"not-an-elf-binary") is False

    # Valid ELF stored for user-a must never be visible to user-b
    elf = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 32
    assert cache.put(spec_a, elf) is True
    assert cache.get(spec_a) == elf
    assert cache.get(spec_b) is None


# ---------------------------------------------------------------------------
# 5. Language Toolchain Abstraction
# ---------------------------------------------------------------------------


def test_language_toolchain_registry():
    tc = get_toolchain("cpp17")
    assert tc == CPP17_TOOLCHAIN
    assert tc.language_id == "cpp17"
    with pytest.raises(ValueError):
        get_toolchain("unsupported-lang")


# ---------------------------------------------------------------------------
# 6. Validation Integrity & Partial Recovery (All Verdict Edge Cases)
# ---------------------------------------------------------------------------


def test_classify_case_outcome_strict_separation():
    assert classify_case_outcome(reference_status="ok", candidate_status="ok", outputs_match=True) == CaseOutcomeV2.PASS
    assert classify_case_outcome(reference_status="ok", candidate_status="ok", outputs_match=False) == CaseOutcomeV2.CANDIDATE_FAILURE
    assert classify_case_outcome(reference_status="ok", candidate_status="timeout", outputs_match=None) == CaseOutcomeV2.CANDIDATE_TIMEOUT
    assert classify_case_outcome(reference_status="timeout", candidate_status="ok", outputs_match=None) == CaseOutcomeV2.REFERENCE_TIMEOUT
    assert classify_case_outcome(reference_status="runtime_error", candidate_status="ok", outputs_match=None) == CaseOutcomeV2.REFERENCE_FAILURE
    assert classify_case_outcome(reference_status="infrastructure_error", candidate_status="ok", outputs_match=None) == CaseOutcomeV2.INFRASTRUCTURE_FAILURE
    assert classify_case_outcome(reference_status="ok", candidate_status="infrastructure_error", outputs_match=None) == CaseOutcomeV2.INFRASTRUCTURE_FAILURE
    assert classify_case_outcome(reference_status="ok", candidate_status="ok", outputs_match=True, budget_exhausted=True) == CaseOutcomeV2.BUDGET_EXHAUSTED
    assert classify_case_outcome(reference_status=None, candidate_status=None, outputs_match=None) == CaseOutcomeV2.NOT_EXECUTED


def test_aggregate_never_reports_verified_correct_when_incomplete_or_inconclusive():
    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2", "t3"],
        outcomes_by_case={
            "t1": CaseOutcomeV2.PASS,
            "t2": CaseOutcomeV2.INFRASTRUCTURE_FAILURE,
        },
    )
    assert summary.verdict != AggregateVerdictV2.VERIFIED_CORRECT
    assert summary.verdict == AggregateVerdictV2.PARTIALLY_COMPLETED
    assert summary.complete is False
    assert summary.passed_tests == 1
    assert summary.infrastructure_failures == 1
    assert summary.unexecuted_tests == 1
    assert set(summary.unfinished_case_ids) == {"t2", "t3"}


def test_aggregate_preserves_verified_counterexample_even_with_partial_infra_failure():
    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2", "t3"],
        outcomes_by_case={
            "t1": CaseOutcomeV2.CANDIDATE_FAILURE,
            "t2": CaseOutcomeV2.INFRASTRUCTURE_FAILURE,
        },
    )
    assert summary.verdict == AggregateVerdictV2.VERIFIED_FAILURE_FOUND
    assert summary.has_verified_counterexample is True
    assert summary.verified_failed_tests == 1
    assert summary.complete is False


def test_aggregate_reference_compile_failure_is_inconclusive_not_candidate_failure():
    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2"],
        outcomes_by_case={},
        reference_compile_status="compile_error",
    )
    assert summary.verdict == AggregateVerdictV2.INCONCLUSIVE
    assert summary.has_verified_counterexample is False


def test_aggregate_all_pass_is_verified_correct():
    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2"],
        outcomes_by_case={"t1": CaseOutcomeV2.PASS, "t2": CaseOutcomeV2.PASS},
    )
    assert summary.verdict == AggregateVerdictV2.VERIFIED_CORRECT
    assert summary.complete is True
    assert summary.unfinished_case_ids == []


def test_select_resumable_cases_returns_only_unfinished():
    resumable = select_resumable_cases(
        planned_case_ids=["t1", "t2", "t3", "t4"],
        outcomes_by_case={
            "t1": CaseOutcomeV2.PASS,
            "t2": CaseOutcomeV2.INFRASTRUCTURE_FAILURE,
            "t3": CaseOutcomeV2.BUDGET_EXHAUSTED,
        },
    )
    assert resumable == ["t2", "t3", "t4"]
