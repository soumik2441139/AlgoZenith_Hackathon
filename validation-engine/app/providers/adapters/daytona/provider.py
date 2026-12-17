"""Daytona Sandboxes execution provider adapter for CodeDNA V2.

Implements the universal `ExecutionProvider` protocol AND the `SandboxRunner`
compatibility wrapper (`DaytonaSandboxRunner`) using Daytona Python SDK 2.x:
  - Disabled and fail-closed by default (`DAYTONA_ENABLED=false`).
  - Strict network isolation (`NetworkPolicy(version=1, block_all=True)`).
  - Strict resource bounds (`Resources(cpu=..., memory_mib=..., disk=1)`).
  - Zero secret propagation (`env={}` on sandbox creation and every exec call).
  - Single-compile, multi-testcase fresh-child-process batch execution.
  - Unconditional ephemeral sandbox deletion in `finally:` with cleanup failure tracking.
  - Transactional pre-admission spending guard integrated with `execution_spend_ledger`
    (`provider="daytona"`).
"""

from __future__ import annotations

import logging
import os
import shlex
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from ....batch_protocol import BatchCaseInput, BatchExecutionOutcome
from ....modal_sandbox import DatabaseModalSpendGuard, ModalSpendGuard
from ....models import ExecutionResult
from ...capabilities import IsolationProfile, ProviderCapabilities
from ...errors import (
    ErrorCategory,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderUnavailableError,
)
from ...models import (
    NormalizedBatchResult,
    NormalizedCaseResult,
    NormalizedCompileResult,
    NormalizedExecutionStatus,
    ProviderHealth,
    ProviderHealthStatus,
    ProviderUsageRecord,
    RESOURCE_PROFILES,
    ResourceProfileName,
    SandboxConfig,
    SandboxLifecycleState,
    SandboxSession,
)

_LOG = logging.getLogger(__name__)

# Conservative Daytona compute rate estimate (USD/sec for 1 vCPU + 0.5 GiB RAM)
DAYTONA_ESTIMATED_USD_PER_SEC = 0.000020
DAYTONA_MIN_RESERVE_USD = 0.0015
DAYTONA_OUTPUT_LIMIT_BYTES = 16384
DAYTONA_DEFAULT_IMAGE = "gcc:13-bookworm"
DAYTONA_BUDGET_THRESHOLDS = (
    (1.00, "cap_reached_100pct"),
    (0.95, "critical_95pct"),
    (0.90, "high_90pct"),
    (0.75, "elevated_75pct"),
    (0.50, "notice_50pct"),
)


def evaluate_daytona_budget_warning(spent_usd: float, max_monthly_usd: float) -> dict[str, Any]:
    """Compute exact utilization and warning threshold (50/75/90/95/100%)."""
    cap = max(0.0, float(max_monthly_usd))
    spent = max(0.0, float(spent_usd))
    remaining = max(0.0, round(cap - spent, 6))
    ratio = (spent / cap) if cap > 0 else 1.0
    level = "normal"
    for thresh, label in DAYTONA_BUDGET_THRESHOLDS:
        if ratio >= thresh:
            level = label
            break
    return {
        "max_monthly_usd": round(cap, 6),
        "spent_usd": round(spent, 6),
        "remaining_usd": remaining,
        "utilization_pct": round(ratio * 100.0, 2),
        "warning_level": level,
    }


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _build_daytona_spend_guard(
    *,
    max_monthly_usd: float | None = None,
    database_url: str | None = None,
    state_path: Path | None = None,
) -> ModalSpendGuard | DatabaseModalSpendGuard:
    cap = float(
        max_monthly_usd
        if max_monthly_usd is not None
        else os.getenv("CODEDNA_DAYTONA_MAX_MONTHLY_USD", "0.50")
    )
    db_url = (
        database_url
        if database_url is not None
        else os.getenv("CODEDNA_DAYTONA_SPEND_DATABASE_URL", "")
    ).strip()
    if db_url:
        return DatabaseModalSpendGuard(
            database_url=db_url,
            max_monthly_usd=cap,
            provider="daytona",
        )
    ledger_raw = (
        str(state_path)
        if state_path is not None
        else os.getenv("CODEDNA_DAYTONA_SPEND_LEDGER_PATH", "")
    ).strip()
    return ModalSpendGuard(
        max_monthly_usd=cap,
        state_path=Path(ledger_raw) if ledger_raw else None,
        require_durable=False,
    )


def _truncate_output(text: str, limit: int = DAYTONA_OUTPUT_LIMIT_BYTES) -> tuple[str, bool]:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return text, False
    return encoded[:limit].decode("utf-8", errors="replace"), True


def _sdk_available() -> bool:
    try:
        import daytona.v0  # noqa: F401

        return True
    except ImportError:
        return False


class DaytonaExecutionProvider:
    """Interchangeable Daytona sandbox execution provider (SDK 2.x, fail-closed by default)."""

    provider_id = "daytona"
    provider_name = "Daytona Sandboxes"
    provider_version = "2.15.0"
    runtime_type = "sandbox_vm_container"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        server_url: str | None = None,
        image: str | None = None,
        enabled: bool | None = None,
        startup_timeout_seconds: float = 45.0,
        cleanup_timeout_seconds: float = 30.0,
        max_monthly_usd: float | None = None,
        spend_guard: Any | None = None,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._api_key = (api_key if api_key is not None else os.getenv("DAYTONA_API_KEY", "")).strip()
        self._server_url = (
            server_url
            if server_url is not None
            else os.getenv("DAYTONA_SERVER_URL", "https://app.daytona.io/api")
        ).strip()
        self._image = (
            image
            if image is not None
            else os.getenv("CODEDNA_DAYTONA_SANDBOX_IMAGE", DAYTONA_DEFAULT_IMAGE)
        ).strip() or DAYTONA_DEFAULT_IMAGE
        self._enabled = (
            bool(enabled)
            if enabled is not None
            else _parse_bool(os.getenv("DAYTONA_ENABLED"), False)
        )
        self._startup_timeout_seconds = max(5.0, float(startup_timeout_seconds))
        self._cleanup_timeout_seconds = max(5.0, float(cleanup_timeout_seconds))
        self._client_factory = client_factory
        self._spend_guard = (
            spend_guard
            if spend_guard is not None
            else _build_daytona_spend_guard(max_monthly_usd=max_monthly_usd)
        )
        self.cleanup_failures = 0
        self.invocation_count = 0
        self._active_sandboxes: dict[str, Any] = {}

    def _is_configured(self) -> bool:
        return self._enabled and bool(self._api_key) and bool(self._server_url)

    def _has_transport(self) -> bool:
        return self._client_factory is not None or _sdk_available()

    def _build_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory()
        from daytona import Daytona, DaytonaConfig

        return Daytona(
            DaytonaConfig(
                api_key=self._api_key,
                request_timeout=self._startup_timeout_seconds,
            )
        )

    def health(self) -> ProviderHealth:
        if not self._is_configured():
            return ProviderHealth(
                provider_id=self.provider_id,
                status=ProviderHealthStatus.NOT_CONFIGURED,
                available=False,
                runtime_type=self.runtime_type,
                identity="daytona-not-configured",
                message="Daytona adapter is disabled or missing DAYTONA_API_KEY / DAYTONA_SERVER_URL.",
                cleanup_failures=self.cleanup_failures,
            )
        if not self._has_transport():
            return ProviderHealth(
                provider_id=self.provider_id,
                status=ProviderHealthStatus.UNAVAILABLE,
                available=False,
                runtime_type=self.runtime_type,
                identity="daytona-sdk-missing",
                message="Daytona Python SDK 2.x is not installed.",
                cleanup_failures=self.cleanup_failures,
            )
        snap = self._spend_guard.snapshot()
        if snap.get("corrupt"):
            return ProviderHealth(
                provider_id=self.provider_id,
                status=ProviderHealthStatus.UNAVAILABLE,
                available=False,
                runtime_type=self.runtime_type,
                identity="daytona-ledger-corrupt",
                message="Daytona spend ledger is unavailable; failing closed.",
                cleanup_failures=self.cleanup_failures,
            )
        if float(snap.get("spent_usd", 0.0)) >= float(snap.get("max_monthly_usd", 0.5)):
            return ProviderHealth(
                provider_id=self.provider_id,
                status=ProviderHealthStatus.PAUSED,
                available=False,
                runtime_type=self.runtime_type,
                identity=f"daytona:{self._image}",
                message="Daytona monthly spending cap reached.",
                cleanup_failures=self.cleanup_failures,
            )
        return ProviderHealth(
            provider_id=self.provider_id,
            status=ProviderHealthStatus.HEALTHY,
            available=True,
            runtime_type=self.runtime_type,
            identity=f"daytona:{self._image}",
            message="Daytona SDK 2.x ready (network_block_all=True, ephemeral sandboxes).",
            cleanup_failures=self.cleanup_failures,
        )

    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            batch_execution=True,
            persistent_filesystem=True,
            snapshot_support=True,
            warm_pools=False,
            vm_isolation=False,
            gvisor_isolation=False,
            network_isolation=True,
            resource_limits=True,
            region_selection=True,
            parallel_execution=True,
            cancellation=True,
            streaming_output=False,
            process_isolation=True,
            cost_estimation=True,
            isolation_profile=IsolationProfile.HARDENED_CONTAINER,
            supported_runtimes=("cpp17",),
        )

    def _require_ready(self, operation: str) -> None:
        if not self._is_configured():
            raise ProviderConfigurationError(
                f"Daytona provider is not configured/enabled for '{operation}'. "
                "Set DAYTONA_ENABLED=true, DAYTONA_API_KEY, and DAYTONA_SERVER_URL.",
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                provider_id=self.provider_id,
                retryable=False,
            )
        if not self._has_transport():
            raise ProviderCapabilityError(
                f"Daytona Python SDK 2.x is not installed for '{operation}'. "
                "Do not silently fall back to another provider.",
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                provider_id=self.provider_id,
                retryable=False,
            )

    def _reserve_budget(self, estimated_seconds: float) -> float:
        reserve_usd = max(DAYTONA_MIN_RESERVE_USD, round(estimated_seconds * DAYTONA_ESTIMATED_USD_PER_SEC, 6))
        allowed, reason = self._spend_guard.reserve(estimated_usd=reserve_usd)
        snap = self._spend_guard.snapshot()
        warn_info = evaluate_daytona_budget_warning(
            float(snap.get("spent_usd", 0.0)),
            float(snap.get("max_monthly_usd", 0.50)),
        )
        if warn_info["warning_level"] != "normal":
            _LOG.warning(
                "Daytona budget threshold alert [%s]: $%.4f / $%.2f (%.1f%% consumed, $%.4f remaining)",
                warn_info["warning_level"],
                warn_info["spent_usd"],
                warn_info["max_monthly_usd"],
                warn_info["utilization_pct"],
                warn_info["remaining_usd"],
            )
        if not allowed:
            raise ProviderUnavailableError(
                f"Daytona spending cap reached ({reason}).",
                category=ErrorCategory.BUDGET_EXHAUSTED,
                provider_id=self.provider_id,
                retryable=False,
            )
        return reserve_usd

    def _create_isolated_sandbox(self, client: Any, config: SandboxConfig) -> tuple[Any, float]:
        profile = RESOURCE_PROFILES.get(
            config.resource_profile,
            RESOURCE_PROFILES[ResourceProfileName.STANDARD],
        )
        t0 = time.monotonic()
        cpu_int = max(1, int(round(profile.cpu_cores)))
        mem_gib = max(1, int((profile.compile_memory_mib + 1023) // 1024))
        labels = {
            "codedna_role": config.role,
            "codedna_job": config.job_id[:48],
        }
        if self._client_factory is not None and hasattr(client, "v2"):
            # Offline test stub compatibility
            sb = client.v2.create(
                self._image,
                env={},
                persistent=False,
                wait_seconds=int(self._startup_timeout_seconds),
                network_policy={"block_all": True},
                labels=labels,
            )
        else:
            from daytona.v0 import CreateSandboxFromImageParams, Resources

            params = CreateSandboxFromImageParams(
                image=self._image,
                env_vars={},  # NEVER pass host secrets or DAYTONA_API_KEY into sandbox
                network_block_all=True,
                ephemeral=True,
                public=False,
                resources=Resources(cpu=cpu_int, memory=mem_gib, disk=1),
                labels=labels,
            )
            sb = client.v0.create(params, timeout=self._startup_timeout_seconds)
        startup_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return sb, startup_ms

    @staticmethod
    def _upload_bytes(sb: Any, remote_path: str, data: bytes) -> None:
        if hasattr(sb.fs, "upload_file"):
            sb.fs.upload_file(data, remote_path)
        else:
            sb.fs.write_bytes(remote_path, data)

    @staticmethod
    def _exec_cmd(sb: Any, command: str, *, timeout: float) -> tuple[int | None, str, str]:
        if hasattr(sb, "process") and hasattr(sb.process, "exec"):
            res = sb.process.exec(command, env={}, timeout=max(1, int(round(timeout))))
            exit_code = getattr(res, "exit_code", None)
            stdout = str(getattr(res, "result", "") or "")
            stderr = ""
            artifacts = getattr(res, "artifacts", None)
            if artifacts is not None and getattr(artifacts, "stdout", None):
                stdout = str(artifacts.stdout)
            return exit_code, stdout, stderr
        res = sb.exec(command=command, env={}, timeout=timeout + 5.0, execution_timeout=timeout)
        return (
            getattr(res, "exit_code", None),
            str(getattr(res, "stdout", "") or ""),
            str(getattr(res, "stderr", "") or ""),
        )

    def _destroy_sandbox(self, sb: Any, session: SandboxSession) -> None:
        self._active_sandboxes.pop(session.sandbox_id, None)
        try:
            sb.delete(timeout=self._cleanup_timeout_seconds)
            session.state = SandboxLifecycleState.TERMINATED
            session.cleanup_status = "ok"
        except Exception as exc:
            self.cleanup_failures += 1
            session.state = SandboxLifecycleState.CLEANUP_FAILED
            session.cleanup_status = f"failed: {type(exc).__name__}"
            if hasattr(self._spend_guard, "record_cleanup_failure"):
                self._spend_guard.record_cleanup_failure(
                    sandbox_id=session.sandbox_id,
                    error_message=f"Daytona cleanup failed: {type(exc).__name__}",
                )
            _LOG.error("Daytona sandbox cleanup failed for %s: %s", session.sandbox_id, type(exc).__name__)

    def compile_and_run_batch(
        self,
        *,
        config: SandboxConfig,
        source: str,
        cases: list[BatchCaseInput],
        compile_timeout: float,
        run_timeout: float,
    ) -> tuple[SandboxSession, NormalizedBatchResult, ProviderUsageRecord]:
        self._require_ready("compile_and_run_batch")
        est_wall = compile_timeout + max(1, len(cases)) * min(run_timeout, 4.0)
        reserved_usd = self._reserve_budget(est_wall)
        self.invocation_count += 1

        batch_id = f"daytona-batch-{uuid.uuid4().hex[:10]}"
        exec_id = f"exec-{uuid.uuid4().hex[:10]}"
        total_start = time.monotonic()
        client: Any = None
        sb: Any = None
        session = SandboxSession(
            sandbox_id=f"pending-{uuid.uuid4().hex[:8]}",
            provider_id=self.provider_id,
            role=config.role,
            runtime_type=self.runtime_type,
            state=SandboxLifecycleState.CREATING,
        )

        try:
            client = self._build_client()
            sb, startup_ms = self._create_isolated_sandbox(client, config)
            session.sandbox_id = str(getattr(sb, "id", session.sandbox_id))
            session.startup_ms = int(startup_ms)
            session.state = SandboxLifecycleState.RUNNING
            self._active_sandboxes[session.sandbox_id] = sb

            # 1. Upload C++17 source and compile once into root-owned read-only binary directory
            # Untrusted testcases execute as unprivileged `nobody` (65534:65534) so candidate code
            # cannot chmod/overwrite the compiled binary or tamper with other testcases.
            self._upload_bytes(sb, "/tmp/main.cpp", source.encode("utf-8"))
            t_comp = time.monotonic()
            comp_exit, raw_comp_out, raw_comp_err = self._exec_cmd(
                sb,
                (
                    "mkdir -p /opt/codedna_bin && chmod 755 /opt/codedna_bin && "
                    "g++ -std=c++17 -O2 -pipe -Wall -Wextra -o /opt/codedna_bin/submission /tmp/main.cpp 2>&1 && "
                    "chown root:root /opt/codedna_bin/submission && chmod 555 /opt/codedna_bin/submission && "
                    "chmod 555 /opt/codedna_bin && rm -f /tmp/main.cpp"
                ),
                timeout=compile_timeout,
            )
            comp_ms = round((time.monotonic() - t_comp) * 1000)
            comp_stderr, _ = _truncate_output(raw_comp_err or (raw_comp_out if comp_exit != 0 else ""))
            comp_stdout, _ = _truncate_output(raw_comp_out if comp_exit == 0 else "")

            if comp_exit != 0:
                comp_status = (
                    NormalizedExecutionStatus.TIMEOUT
                    if comp_exit == 124
                    else NormalizedExecutionStatus.COMPILE_ERROR
                )
                compile_norm = NormalizedCompileResult(
                    status=comp_status,
                    exit_code=comp_exit,
                    stdout=comp_stdout,
                    stderr=comp_stderr,
                    duration_ms=comp_ms,
                )
                elapsed = max(0.01, time.monotonic() - total_start)
                actual_usd = round(elapsed * DAYTONA_ESTIMATED_USD_PER_SEC, 6)
                batch_norm = NormalizedBatchResult(
                    batch_id=batch_id,
                    provider_id=self.provider_id,
                    sandbox_id=session.sandbox_id,
                    compile_result=compile_norm,
                    case_results=[],
                    total_tests=len(cases),
                    completed_tests=0,
                    failed_tests=0,
                    inconclusive_tests=len(cases),
                    total_duration_ms=round(elapsed * 1000),
                    timings={"startup_ms": startup_ms, "compile_ms": float(comp_ms)},
                )
                usage = ProviderUsageRecord(
                    provider_id=self.provider_id,
                    job_id=config.job_id,
                    sandbox_id=session.sandbox_id,
                    execution_id=exec_id,
                    duration_seconds=round(elapsed, 3),
                    reserved_usd=reserved_usd,
                    actual_usd=actual_usd,
                    settlement_status="settled",
                    cleanup_status="pending",
                    cost_estimation_available=True,
                )
                return session, batch_norm, usage

            compile_norm = NormalizedCompileResult(
                status=NormalizedExecutionStatus.OK,
                exit_code=0,
                stdout=comp_stdout,
                stderr=comp_stderr,
                duration_ms=comp_ms,
            )

            # 2. Execute each testcase in a fresh isolated child process
            case_results: list[NormalizedCaseResult] = []
            completed = 0
            failed = 0
            inconclusive = 0
            run_total_ms = 0.0

            for idx, case in enumerate(cases):
                if config.workflow_deadline is not None and time.monotonic() >= config.workflow_deadline:
                    inconclusive += len(cases) - idx
                    break
                in_path = f"/tmp/case_{idx}.in"
                self._upload_bytes(sb, in_path, case.stdin.encode("utf-8"))
                t_case = time.monotonic()
                timeout_s = max(1, int(round(run_timeout)))
                cpu_s = max(2, timeout_s + 1)
                cap_bytes = DAYTONA_OUTPUT_LIMIT_BYTES + 1
                # Security guarantees enforced per testcase:
                # 1. Unprivileged UID/GID 65534 (nobody) with --no-new-privs (cannot modify root-owned binary).
                # 2. Fresh isolated per-case working directory (chmod 700, deleted after every case).
                # 3. Process/memory/CPU/file-size limits (ulimit -u/-v/-t/-f) + setsid/timeout -s KILL.
                # 4. In-flight stdout/stderr cap (head -c 16385) enforced DURING execution.
                # 5. Unconditional descendant cleanup (pkill -9 -u 65534) after every case.
                cmd = (
                    f"d=$(mktemp -d /tmp/cdna_XXXXXX); "
                    f"chown 65534:65534 \"$d\" && chmod 700 \"$d\" && chmod 444 {in_path}; "
                    f"outf=\"$d/.out\"; errf=\"$d/.err\"; "
                    f"env -i PATH=/usr/bin:/bin HOME=\"$d\" "
                    f"timeout -s KILL -k 1 {timeout_s}s "
                    f"setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs "
                    f"sh -c 'cd \"$1\" && ulimit -u 64 -f 4096 -t {cpu_s} -v 524288 2>/dev/null || true; "
                    f"exec /opt/codedna_bin/submission' _ \"$d\" < {in_path} "
                    f"> >(head -c {cap_bytes} > \"$outf\") 2> >(head -c {cap_bytes} > \"$errf\"); "
                    f"rc=$?; wait 2>/dev/null || true; "
                    f"pkill -9 -u 65534 2>/dev/null || true; "
                    f"cat \"$outf\" 2>/dev/null || true; "
                    f"cat \"$errf\" >&2 2>/dev/null || true; "
                    f"rm -rf \"$d\" {in_path}; exit $rc"
                )
                # Note: execute via bash -c with shlex.quote so process substitution >(...) is preserved literally.
                wrapped_cmd = f"bash -c {shlex.quote(cmd)}"
                try:
                    exit_code, raw_out, raw_err = self._exec_cmd(sb, wrapped_cmd, timeout=run_timeout + 3.0)
                    case_ms = round((time.monotonic() - t_case) * 1000)
                    run_total_ms += case_ms
                    out_txt, out_trunc = _truncate_output(raw_out)
                    err_txt, err_trunc = _truncate_output(raw_err)

                    if out_trunc or err_trunc:
                        status = NormalizedExecutionStatus.OUTPUT_LIMIT
                        failed += 1
                    elif exit_code == 0:
                        status = NormalizedExecutionStatus.OK
                    elif exit_code == 124:
                        status = NormalizedExecutionStatus.TIMEOUT
                        failed += 1
                    elif exit_code == 137:
                        status = NormalizedExecutionStatus.MEMORY_LIMIT
                        failed += 1
                    else:
                        status = NormalizedExecutionStatus.RUNTIME_ERROR
                        failed += 1

                    completed += 1
                    case_results.append(
                        NormalizedCaseResult(
                            testcase_id=case.case_id,
                            status=status,
                            exit_code=exit_code,
                            stdout=out_txt,
                            stderr=err_txt,
                            duration_ms=case_ms,
                            timed_out=(status == NormalizedExecutionStatus.TIMEOUT),
                            resource_limited=(
                                status
                                in {
                                    NormalizedExecutionStatus.MEMORY_LIMIT,
                                    NormalizedExecutionStatus.OUTPUT_LIMIT,
                                }
                            ),
                        )
                    )
                except Exception as exc:
                    case_ms = round((time.monotonic() - t_case) * 1000)
                    inconclusive += 1
                    case_results.append(
                        NormalizedCaseResult(
                            testcase_id=case.case_id,
                            status=NormalizedExecutionStatus.INFRASTRUCTURE_ERROR,
                            stderr=f"Daytona testcase execution error: {type(exc).__name__}",
                            duration_ms=case_ms,
                        )
                    )

            elapsed = max(0.01, time.monotonic() - total_start)
            actual_usd = round(elapsed * DAYTONA_ESTIMATED_USD_PER_SEC, 6)

            batch_norm = NormalizedBatchResult(
                batch_id=batch_id,
                provider_id=self.provider_id,
                sandbox_id=session.sandbox_id,
                compile_result=compile_norm,
                case_results=case_results,
                total_tests=len(cases),
                completed_tests=completed,
                failed_tests=failed,
                inconclusive_tests=inconclusive,
                total_duration_ms=round(elapsed * 1000),
                timings={
                    "startup_ms": startup_ms,
                    "compile_ms": float(comp_ms),
                    "run_total_ms": run_total_ms,
                },
            )
            usage = ProviderUsageRecord(
                provider_id=self.provider_id,
                job_id=config.job_id,
                sandbox_id=session.sandbox_id,
                execution_id=exec_id,
                duration_seconds=round(elapsed, 3),
                reserved_usd=reserved_usd,
                actual_usd=actual_usd,
                settlement_status="settled",
                cleanup_status="pending",
                cost_estimation_available=True,
            )
            return session, batch_norm, usage
        finally:
            if sb is not None:
                self._destroy_sandbox(sb, session)
            if client is not None and hasattr(client, "close"):
                try:
                    client.close()
                except Exception:
                    pass
            # Settle exact wall-clock cost INCLUDING sandbox cleanup duration (idempotent per exec_id)
            total_elapsed = max(0.01, time.monotonic() - total_start)
            settled_usd = max(0.000001, round(total_elapsed * DAYTONA_ESTIMATED_USD_PER_SEC, 6))
            if hasattr(self._spend_guard, "settle"):
                self._spend_guard.settle(
                    reserved_usd=reserved_usd,
                    actual_usd=settled_usd,
                    execution_id=exec_id,
                )

    def compile_single(self, *, config: SandboxConfig, source: str, timeout: float) -> NormalizedCompileResult:
        self._require_ready("compile_single")
        _session, batch, _usage = self.compile_and_run_batch(
            config=config,
            source=source,
            cases=[],
            compile_timeout=timeout,
            run_timeout=1.0,
        )
        return batch.compile_result

    def run_single(
        self,
        *,
        config: SandboxConfig,
        artifact: bytes,
        testcase_id: str,
        stdin: str,
        timeout: float,
    ) -> NormalizedCaseResult:
        self._require_ready("run_single")
        # For single-run compatibility, `artifact` may be UTF-8 C++ source (from DaytonaSandboxRunner)
        source = artifact.decode("utf-8", errors="replace")
        _session, batch, _usage = self.compile_and_run_batch(
            config=config,
            source=source,
            cases=[BatchCaseInput(case_id=testcase_id, stdin=stdin, timeout_seconds=timeout)],
            compile_timeout=max(15.0, timeout),
            run_timeout=timeout,
        )
        if batch.case_results:
            return batch.case_results[0]
        return NormalizedCaseResult(
            testcase_id=testcase_id,
            status=batch.compile_result.status,
            stderr=batch.compile_result.stderr,
            duration_ms=batch.compile_result.duration_ms,
        )

    def cancel(self, sandbox: SandboxSession) -> bool:
        self._require_ready("cancel")
        sb = self._active_sandboxes.get(sandbox.sandbox_id)
        if sb is None:
            return False
        self._destroy_sandbox(sb, sandbox)
        return sandbox.cleanup_status == "ok"

    def cleanup(self, sandbox: SandboxSession) -> None:
        sb = self._active_sandboxes.get(sandbox.sandbox_id)
        if sb is None:
            if sandbox.cleanup_status == "pending":
                sandbox.cleanup_status = "ok"
            return
        self._destroy_sandbox(sb, sandbox)


class DaytonaSandboxRunner:
    """`SandboxRunner` compatibility wrapper exposing `DaytonaExecutionProvider` to `Engine`."""

    provider_name = "daytona"

    def __init__(self, provider: DaytonaExecutionProvider | None = None) -> None:
        self.provider = provider or DaytonaExecutionProvider()

    @property
    def cleanup_failures(self) -> int:
        return self.provider.cleanup_failures

    def available(self) -> bool:
        return self.provider.health().available

    def identity(self) -> str:
        return self.provider.health().identity

    def compile(self, source: str, timeout: float) -> tuple[bytes | None, ExecutionResult]:
        cfg = SandboxConfig(job_id="daytona-compile", role="candidate")
        res = self.provider.compile_single(config=cfg, source=source, timeout=timeout)
        ok = res.status == NormalizedExecutionStatus.OK
        return (
            source.encode("utf-8") if ok else None,
            ExecutionResult(
                status=res.status.value,
                stdout=res.stdout,
                stderr=res.stderr,
                duration_ms=res.duration_ms,
                exit_code=res.exit_code,
            ),
        )

    def run(self, artifact: bytes, stdin: str, timeout: float) -> ExecutionResult:
        cfg = SandboxConfig(job_id="daytona-run", role="candidate")
        res = self.provider.run_single(
            config=cfg,
            artifact=artifact,
            testcase_id="single",
            stdin=stdin,
            timeout=timeout,
        )
        return ExecutionResult(
            status=res.status.value,
            stdout=res.stdout,
            stderr=res.stderr,
            duration_ms=res.duration_ms,
            exit_code=res.exit_code,
        )

    def compile_and_run_batch(
        self,
        source: str,
        cases: list[BatchCaseInput],
        compile_timeout: float,
        run_timeout: float,
        *,
        role: str = "candidate",
        workflow_deadline: float | None = None,
    ) -> BatchExecutionOutcome:
        cfg = SandboxConfig(
            job_id=f"daytona-{role}",
            role=role,
            workflow_deadline=workflow_deadline,
        )
        _sess, batch, _usage = self.provider.compile_and_run_batch(
            config=cfg,
            source=source,
            cases=cases,
            compile_timeout=compile_timeout,
            run_timeout=run_timeout,
        )
        comp = ExecutionResult(
            status=batch.compile_result.status.value,
            stdout=batch.compile_result.stdout,
            stderr=batch.compile_result.stderr,
            duration_ms=batch.compile_result.duration_ms,
            exit_code=batch.compile_result.exit_code,
        )
        results = [
            ExecutionResult(
                status=c.status.value,
                stdout=c.stdout,
                stderr=c.stderr,
                duration_ms=c.duration_ms,
                exit_code=c.exit_code,
            )
            for c in batch.case_results
        ]
        return BatchExecutionOutcome(
            compile_result=comp,
            case_results=results,
            timings=batch.timings,
        )
