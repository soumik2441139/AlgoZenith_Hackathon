"""Docker execution provider adapter wrapping DockerRunner into the universal ExecutionProvider contract."""

from __future__ import annotations

import time
import uuid

from ....batch_protocol import BatchCaseInput
from ....execution import DockerRunner
from ...capabilities import IsolationProfile, ProviderCapabilities
from ...models import (
    NormalizedBatchResult,
    NormalizedCaseResult,
    NormalizedCompileResult,
    NormalizedExecutionStatus,
    ProviderHealth,
    ProviderHealthStatus,
    ProviderUsageRecord,
    SandboxConfig,
    SandboxLifecycleState,
    SandboxSession,
)


def _map_status(raw: str) -> NormalizedExecutionStatus:
    try:
        return NormalizedExecutionStatus(raw)
    except ValueError:
        return NormalizedExecutionStatus.INFRASTRUCTURE_ERROR


class DockerExecutionProvider:
    """Hardened local/CI Linux Docker execution adapter."""

    provider_id = "docker"
    provider_name = "Docker Engine (Linux Container)"
    provider_version = "2.0.0"
    runtime_type = "hardened_container"

    def __init__(self, runner: DockerRunner | None = None) -> None:
        self._runner = runner or DockerRunner()

    @property
    def underlying_runner(self) -> DockerRunner:
        return self._runner

    def health(self) -> ProviderHealth:
        avail = self._runner.available()
        return ProviderHealth(
            provider_id=self.provider_id,
            status=ProviderHealthStatus.HEALTHY if avail else ProviderHealthStatus.UNAVAILABLE,
            available=avail,
            runtime_type=self.runtime_type,
            identity=self._runner.identity(),
            message="Local Linux Docker sandbox ready." if avail else "Docker daemon or sandbox image unavailable.",
        )

    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            batch_execution=True,
            persistent_filesystem=False,
            snapshot_support=False,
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

    def compile_and_run_batch(
        self,
        *,
        config: SandboxConfig,
        source: str,
        cases: list[BatchCaseInput],
        compile_timeout: float,
        run_timeout: float,
    ) -> tuple[SandboxSession, NormalizedBatchResult, ProviderUsageRecord]:
        t0 = time.monotonic()
        sb_id = f"docker-{uuid.uuid4().hex[:12]}"
        session = SandboxSession(
            sandbox_id=sb_id,
            provider_id=self.provider_id,
            role=config.role,
            runtime_type=self.runtime_type,
            state=SandboxLifecycleState.RUNNING,
        )
        outcome = self._runner.compile_and_run_batch(
            source,
            cases,
            compile_timeout,
            run_timeout,
            workflow_deadline=config.workflow_deadline,
        )
        dur_s = round(time.monotonic() - t0, 4)
        session.state = SandboxLifecycleState.TERMINATED
        session.cleanup_status = "ok"
        session.startup_ms = round(float(outcome.timings.get("startup_s", 0.0)) * 1000)

        comp = outcome.compile_result
        norm_compile = NormalizedCompileResult(
            status=_map_status(comp.status),
            exit_code=comp.exit_code,
            stdout=comp.stdout,
            stderr=comp.stderr,
            duration_ms=comp.duration_ms,
        )
        norm_cases = [
            NormalizedCaseResult(
                testcase_id=case.case_id,
                status=_map_status(res.status),
                exit_code=res.exit_code,
                stdout=res.stdout,
                stderr=res.stderr,
                duration_ms=res.duration_ms,
                timed_out=(res.status == "timeout"),
                resource_limited=(res.status in ("memory_limit", "output_limit")),
            )
            for case, res in zip(cases, outcome.case_results)
        ]
        batch = NormalizedBatchResult(
            batch_id=f"batch-{uuid.uuid4().hex[:10]}",
            provider_id=self.provider_id,
            sandbox_id=sb_id,
            compile_result=norm_compile,
            case_results=norm_cases,
            total_tests=len(cases),
            completed_tests=len(norm_cases),
            failed_tests=sum(1 for c in norm_cases if c.status != NormalizedExecutionStatus.OK),
            inconclusive_tests=sum(1 for c in norm_cases if c.status == NormalizedExecutionStatus.INFRASTRUCTURE_ERROR),
            total_duration_ms=round(dur_s * 1000),
            timings=dict(outcome.timings),
        )
        usage = ProviderUsageRecord(
            provider_id=self.provider_id,
            job_id=config.job_id,
            sandbox_id=sb_id,
            execution_id=batch.batch_id,
            duration_seconds=dur_s,
            reserved_usd=None,
            actual_usd=None,
            settlement_status="unavailable",
            cleanup_status="ok",
            cost_estimation_available=False,
        )
        return session, batch, usage

    def compile_single(self, *, config: SandboxConfig, source: str, timeout: float) -> NormalizedCompileResult:
        art, res = self._runner.compile(source, timeout)
        return NormalizedCompileResult(
            status=_map_status(res.status),
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            duration_ms=res.duration_ms,
            artifact=art,
        )

    def run_single(
        self,
        *,
        config: SandboxConfig,
        artifact: bytes,
        testcase_id: str,
        stdin: str,
        timeout: float,
    ) -> NormalizedCaseResult:
        res = self._runner.run(artifact, stdin, timeout)
        return NormalizedCaseResult(
            testcase_id=testcase_id,
            status=_map_status(res.status),
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            duration_ms=res.duration_ms,
            timed_out=(res.status == "timeout"),
            resource_limited=(res.status in ("memory_limit", "output_limit")),
        )

    def cancel(self, sandbox: SandboxSession) -> bool:
        sandbox.state = SandboxLifecycleState.TERMINATED
        return True

    def cleanup(self, sandbox: SandboxSession) -> None:
        sandbox.state = SandboxLifecycleState.TERMINATED
        sandbox.cleanup_status = "ok"
