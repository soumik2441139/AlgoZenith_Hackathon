"""Docker-only execution of untrusted C++17 source and artifacts."""

import json
import logging
import math
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from typing import BinaryIO, Protocol

from .inputs import MAX_STDIN_BYTES
from .models import ExecutionResult


ARTIFACT_LIMIT = 1024 * 1024
OUTPUT_LIMIT = 16 * 1024  # per stdout/stderr stream
SOURCE_LIMIT = 256 * 1024
CONTROL_TIMEOUT = 4.0
START_MARKER = b'CodeDNA sandbox child started\n'
_LOG = logging.getLogger(__name__)
_IMAGE_ID = re.compile(r'sha256:[0-9a-f]{64}')
_IMAGE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}')
_DAEMON_LIMITS = ('MemoryLimit', 'SwapLimit', 'CpuCfsQuota', 'PidsLimit')
_FIXED_FLAGS = (
    '--interactive', '--pull=never', '--network=none', '--read-only', '--init=false',
    '--ipc=private', '--cgroupns=private',
    '--user=65534:65534', '--cap-drop=ALL', '--security-opt=no-new-privileges=true',
    '--log-driver=none', '--cpus=1', '--pids-limit=32', '--shm-size=1m',
    '--ulimit=core=0:0', '--ulimit=nofile=64:64', '--ulimit=cpu=30:31',
    '--ulimit=fsize=2097152:2097152', '--workdir=/sandbox',
    '--tmpfs=/sandbox:rw,exec,nosuid,nodev,size=16m,mode=1777',
    '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777',
    '--entrypoint=/usr/bin/python3',
)
_PROXY_FLAGS = tuple(
    f'--env={spelling}='
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'FTP_PROXY', 'NO_PROXY', 'ALL_PROXY')
    for spelling in (key, key.lower())
)


@dataclass
class _Attached:
    stdout: bytes
    stderr: bytes
    forced_status: str | None = None
    returncode: int | None = None


def _drain(stream: BinaryIO, buffer: bytearray, limit: int, overflow: threading.Event) -> None:
    with stream:
        while chunk := stream.read(4096):
            remaining = limit - len(buffer)
            buffer.extend(chunk[:remaining])
            if len(chunk) > remaining:
                overflow.set()


def _feed(stream: BinaryIO, payload: bytes) -> None:
    try:
        with stream:
            remaining = memoryview(payload)
            while remaining:
                written = stream.write(remaining)
                if not written:
                    break
                remaining = remaining[written:]
    except OSError:
        # Programs may exit or decline to consume all the supplied stdin.
        pass


def _attached_command(
    command: list[str], payload: bytes, deadline: float, stdout_limit: int, *,
    stderr_limit: int = OUTPUT_LIMIT, env: dict[str, str] | None = None,
) -> _Attached:
    stdout = bytearray()
    stderr = bytearray()
    overflow = threading.Event()
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        bufsize=0, env=env,
    ) as process:
        assert process.stdin is not None and process.stdout is not None and process.stderr is not None
        threads = (
            threading.Thread(target=_feed, args=(process.stdin, payload), daemon=True),
            threading.Thread(target=_drain, args=(process.stdout, stdout, stdout_limit, overflow), daemon=True),
            threading.Thread(target=_drain, args=(process.stderr, stderr, stderr_limit, overflow), daemon=True),
        )
        for worker in threads:
            worker.start()
        reason = None
        while process.poll() is None:
            remaining = deadline - time.monotonic()
            if overflow.is_set() or remaining <= 0:
                reason = 'output_limit' if overflow.is_set() else 'timeout'
                process.kill()
                break
            overflow.wait(min(0.02, remaining))
        process.wait()
        for worker in threads:
            worker.join()
        if overflow.is_set():
            reason = 'output_limit'
        return _Attached(bytes(stdout), bytes(stderr), reason, process.returncode)


def _infrastructure(message: str = 'Isolated Docker execution is unavailable.') -> ExecutionResult:
    return ExecutionResult(status='infrastructure_error', stderr=message)


class SandboxRunner(Protocol):
    """Provider-independent contract for isolated C++17 compilation and execution.

    Every implementation MUST guarantee:
      - Trusted reference, untrusted candidate, and each mutant execute in separate isolated sandboxes.
      - Complete network denial (no outbound internet, metadata, or private VPC access).
      - No host/DB/cloud secrets exposed in sandbox environment or filesystem.
      - Enforced CPU, memory, PID, output-size, and wall-clock limits.
      - Guaranteed sandbox termination and cleanup on every exit path.
    """

    def available(self) -> bool: ...
    def identity(self) -> str: ...
    def compile(self, source: str, timeout: float) -> tuple[bytes | None, ExecutionResult]: ...
    def run(self, artifact: bytes, stdin: str, timeout: float) -> ExecutionResult: ...


def build_sandbox_runner(provider: str | None = None) -> SandboxRunner:
    """Select the configured execution provider; defaults to existing local DockerRunner."""
    selected = (provider or os.environ.get('CODEDNA_EXECUTION_PROVIDER', 'docker')).strip().lower()
    if selected == 'docker':
        return DockerRunner()
    if selected == 'modal':
        from .modal_sandbox import (
            MODAL_REMOTE_IO_OVERHEAD_SECONDS,
            MODAL_STARTUP_DEADLINE_SECONDS,
            ModalSandboxRunner,
        )
        return ModalSandboxRunner(
            startup_timeout_seconds=MODAL_STARTUP_DEADLINE_SECONDS,
            remote_io_overhead_seconds=MODAL_REMOTE_IO_OVERHEAD_SECONDS,
        )
    if selected == 'daytona':
        from .providers.adapters.daytona.provider import DaytonaSandboxRunner
        return DaytonaSandboxRunner()
    raise ValueError(f"Unsupported CODEDNA_EXECUTION_PROVIDER: '{selected}'. Expected 'docker', 'modal', or 'daytona'.")


class DockerRunner:
    """Use a trusted local image, Linux resource enforcement and no host fallback."""

    provider_name = "docker"

    def __init__(self) -> None:
        self.docker = shutil.which('docker')
        self.image = os.environ.get('CODEDNA_SANDBOX_IMAGE', 'codedna-sandbox:local')
        self._endpoint: str | None = None
        self._client_env = os.environ.copy()
        self._explicit_client_env = {
            key: value for key, value in self._client_env.items()
            if key not in ('DOCKER_CONTEXT', 'DOCKER_HOST', 'DOCKER_TLS', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH')
        }
        self._image_id: str | None = None
        self._ready = False
        self._retry_after = 0.0
        self._lock = threading.Lock()

    def _docker_command(self, *args: str) -> list[str]:
        if not self.docker or not self._endpoint:
            raise OSError('Local Docker endpoint is unavailable')
        return [self.docker, f'--host={self._endpoint}', *args]

    def _control(self, *args: str, timeout: float = CONTROL_TIMEOUT) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            self._docker_command(*args), stdin=subprocess.DEVNULL, capture_output=True,
            env=self._explicit_client_env, timeout=timeout, check=False,
        )

    def _bind_local_endpoint(self) -> None:
        if self._endpoint:
            return
        configured_context = self._client_env.get('DOCKER_CONTEXT')
        endpoint = self._client_env.get('DOCKER_HOST') if not configured_context else None
        if not endpoint and self.docker:
            context = subprocess.run(
                [self.docker, 'context', 'inspect', '--format={{.Endpoints.docker.Host}}'],
                stdin=subprocess.DEVNULL, capture_output=True, env=self._client_env,
                timeout=CONTROL_TIMEOUT, check=False,
            )
            if context.returncode:
                raise OSError('Docker context could not be inspected')
            endpoint = context.stdout.decode('utf-8').strip()
        if not endpoint or not endpoint.startswith(('unix:///', 'npipe:////./pipe/')):
            raise OSError('Docker context does not point to a local socket or named pipe')
        self._endpoint = endpoint

    def _resolve(self) -> str | None:
        if not self.docker or not _IMAGE_NAME.fullmatch(self.image):
            return None
        with self._lock:
            if time.monotonic() < self._retry_after:
                return self._image_id if self._ready else None
            self._retry_after = time.monotonic() + 5
            self._ready = False
            try:
                self._bind_local_endpoint()
                daemon_result = self._control('info', '--format={{json .}}')
                if daemon_result.returncode:
                    return None
                daemon = json.loads(daemon_result.stdout)
                if daemon.get('OSType') != 'linux' or not all(daemon.get(key) for key in _DAEMON_LIMITS):
                    return None
                if 'name=seccomp,profile=builtin' not in (daemon.get('SecurityOptions') or []):
                    return None
                image_result = self._control('image', 'inspect', self._image_id or self.image)
                if image_result.returncode:
                    return None
                image, = json.loads(image_result.stdout)
                config = image['Config']
                labels = config.get('Labels') or {}
                if config.get('Volumes') or labels.get('io.codedna.sandbox.protocol') != '1':
                    return None
                if not _IMAGE_ID.fullmatch(image['Id']):
                    return None
                self._image_id = image['Id']
                self._ready = True
                self._retry_after = time.monotonic() + 20
            except (KeyError, OSError, subprocess.SubprocessError, TypeError, ValueError):
                return None
            return self._image_id

    def available(self) -> bool:
        return self._resolve() is not None

    def identity(self) -> str:
        return self._resolve() or 'docker-unavailable'

    def compile(self, source: str, timeout: float) -> tuple[bytes | None, ExecutionResult]:
        try:
            payload = source.encode('utf-8')
        except UnicodeEncodeError:
            return None, ExecutionResult(status='compile_error', stderr='Source must be valid UTF-8.')
        if len(payload) > SOURCE_LIMIT:
            return None, ExecutionResult(status='compile_error', stderr='Source exceeds byte limit.')
        artifact, result = self._sandbox('compile', payload, timeout)
        return (artifact if result.status == 'ok' else None), result

    def run(self, artifact: bytes, stdin: str, timeout: float) -> ExecutionResult:
        input_bytes = stdin.encode('utf-8')
        if not 0 < len(artifact) <= ARTIFACT_LIMIT or len(input_bytes) > MAX_STDIN_BYTES:
            return _infrastructure('Isolated execution input exceeds protocol limits.')
        payload = struct.pack('!I', len(artifact)) + artifact + input_bytes
        _, result = self._sandbox('run', payload, timeout)
        return result

    def compile_and_run_batch(
        self,
        source: str,
        cases: list,
        compile_timeout: float,
        run_timeout: float,
        *,
        workflow_deadline: float | None = None,
    ):
        """Compile source ONCE and run every testcase in a fresh child process inside ONE isolated Docker container."""
        from .batch_protocol import (
            BatchExecutionOutcome,
            decode_compile_and_run_envelope,
            encode_compile_and_run_payload,
        )
        from .modal_wire import WIRE_COMPILE_AND_RUN_BATCH_WRAPPER

        payload, encode_err = encode_compile_and_run_payload(source, cases)
        if encode_err or payload is None:
            err = ExecutionResult(status='compile_error', stderr=encode_err or 'Invalid batch input.')
            return BatchExecutionOutcome(compile_result=err, case_results=[])

        image = self._resolve()
        if not image or not self.docker:
            return BatchExecutionOutcome(compile_result=_infrastructure(), case_results=[])
        if not math.isfinite(compile_timeout) or compile_timeout <= 0 or not math.isfinite(run_timeout) or run_timeout <= 0:
            return BatchExecutionOutcome(compile_result=ExecutionResult(status='timeout'), case_results=[])

        started = time.monotonic()
        bounded_compile = max(1.0, min(60.0, float(compile_timeout)))
        bounded_run = max(0.1, min(60.0, float(run_timeout)))
        batch_budget = min(90.0, bounded_run * len(cases) + 2.0)
        total_budget = bounded_compile + batch_budget + 5.0
        deadline = started + total_budget
        if workflow_deadline is not None:
            deadline = min(deadline, workflow_deadline)
        if time.monotonic() >= deadline:
            return BatchExecutionOutcome(compile_result=ExecutionResult(status='timeout'), case_results=[])

        name = f'codedna-batch-{uuid.uuid4().hex}'
        batch_stdout_limit = len(cases) * (OUTPUT_LIMIT * 3 + 2048) + 8192
        try:
            created = self._control(
                'container', 'create', *_FIXED_FLAGS, *_PROXY_FLAGS, f'--name={name}',
                '--label=io.codedna.sandbox=1', '--memory=512m', '--memory-swap=512m',
                image, '-I', '-c', WIRE_COMPILE_AND_RUN_BATCH_WRAPPER,
                '/usr/local/lib/codedna-sandbox.py',
                f'{bounded_compile:.3f}',
                '15.000',
                f'{batch_budget:.3f}',
                timeout=min(CONTROL_TIMEOUT, max(1.0, deadline - time.monotonic())),
            )
            if created.returncode:
                return BatchExecutionOutcome(
                    compile_result=_infrastructure('Docker rejected isolated batch container creation.'),
                    case_results=[],
                )
            t_attach = time.monotonic()
            startup_s = t_attach - started
            attached = _attached_command(
                self._docker_command('container', 'start', '--attach', '--interactive', name),
                payload,
                deadline,
                batch_stdout_limit,
                stderr_limit=OUTPUT_LIMIT + len(START_MARKER),
                env=self._explicit_client_env,
            )
            if attached.forced_status == 'timeout':
                return BatchExecutionOutcome(
                    compile_result=ExecutionResult(status='timeout', duration_ms=round((time.monotonic() - started) * 1000)),
                    case_results=[],
                    timings={'startup_s': round(startup_s, 4), 'total_s': round(time.monotonic() - started, 4)},
                )
            if attached.forced_status == 'output_limit':
                return BatchExecutionOutcome(
                    compile_result=_infrastructure('Docker batch container exceeded envelope output limit.'),
                    case_results=[],
                )
            if not attached.stderr.startswith(START_MARKER):
                return BatchExecutionOutcome(
                    compile_result=_infrastructure('Docker batch container did not confirm startup.'),
                    case_results=[],
                )
            if attached.returncode != 0:
                return BatchExecutionOutcome(
                    compile_result=_infrastructure(f'Docker batch supervisor exited with code {attached.returncode}.'),
                    case_results=[],
                )
            outcome = decode_compile_and_run_envelope(attached.stdout, len(cases))
            outcome.timings['startup_s'] = round(startup_s, 4)
            outcome.timings['total_s'] = round(time.monotonic() - started, 4)
            return outcome
        except (OSError, subprocess.SubprocessError):
            return BatchExecutionOutcome(
                compile_result=_infrastructure('Docker batch control operation failed or timed out.'),
                case_results=[],
            )
        finally:
            self._remove(name)

    def _sandbox(self, operation: str, payload: bytes, timeout: float) -> tuple[bytes, ExecutionResult]:
        image = self._resolve()
        if not image or not self.docker:
            return b'', _infrastructure()
        if not math.isfinite(timeout) or timeout <= 0:
            return b'', ExecutionResult(status='timeout')
        started = time.monotonic()
        deadline = started + min(60, timeout)
        name = f'codedna-{uuid.uuid4().hex}'
        compiling = operation == 'compile'
        memory = '512m' if compiling else '128m'
        try:
            created = self._control(
                'container', 'create', *_FIXED_FLAGS, *_PROXY_FLAGS, f'--name={name}',
                '--label=io.codedna.sandbox=1', f'--memory={memory}', f'--memory-swap={memory}',
                image, '-I', '/usr/local/lib/codedna-sandbox.py', operation,
                timeout=min(CONTROL_TIMEOUT, timeout),
            )
            if created.returncode:
                return b'', _infrastructure('Docker rejected isolated container creation.')
            if time.monotonic() >= deadline:
                return b'', _infrastructure('Docker setup exhausted the execution deadline before the program started.')
            result = _attached_command(
                self._docker_command('container', 'start', '--attach', '--interactive', name),
                payload, deadline, ARTIFACT_LIMIT if compiling else OUTPUT_LIMIT,
                stderr_limit=OUTPUT_LIMIT + len(START_MARKER), env=self._explicit_client_env,
            )
            return self._result(name, result, compiling, started)
        except (OSError, subprocess.SubprocessError):
            return b'', _infrastructure('Docker control operation failed or timed out.')
        finally:
            self._remove(name)

    def _result(self, name: str, result: _Attached, compiling: bool, started: float) -> tuple[bytes, ExecutionResult]:
        exit_code = None
        status = result.forced_status
        inspected = self._control('container', 'inspect', '--format={{json .State}}', name)
        if inspected.returncode:
            return b'', _infrastructure('Docker could not verify the container state.')
        try:
            state = json.loads(inspected.stdout)
        except ValueError:
            return b'', _infrastructure('Docker returned an invalid container state.')
        if not isinstance(state, dict) or state.get('Status') not in ('running', 'exited') or state.get('Error'):
            return b'', _infrastructure('Docker failed to start or finish the isolated program.')
        if not result.stderr.startswith(START_MARKER):
            return b'', _infrastructure('Sandbox did not confirm that the isolated program started.')
        if status is None:
            if state.get('Status') != 'exited':
                return b'', _infrastructure('Docker attach ended before container exit.')
            exit_code = state.get('ExitCode')
            if state.get('OOMKilled'):
                status = 'memory_limit'
            elif exit_code != result.returncode:
                return b'', _infrastructure('Docker attach ended without a verified program exit.')
            elif exit_code == 125:
                return b'', _infrastructure('Sandbox launcher failed while supervising the isolated program.')
            elif exit_code == 0:
                if compiling and not result.stdout.startswith(b'\x7fELF'):
                    return b'', _infrastructure('Sandbox compiler did not produce an executable artifact.')
                status = 'ok'
            elif not compiling:
                status = 'runtime_error'
            elif exit_code == 1:
                status = 'compile_error'
            elif exit_code == 2:
                status = 'output_limit'
            else:
                return b'', _infrastructure('Sandbox compiler initialization failed.')
        stderr = result.stderr[len(START_MARKER):].decode('utf-8', errors='replace')
        stdout = ''
        if not compiling:
            try:
                stdout = result.stdout.decode('utf-8')
            except UnicodeDecodeError:
                stdout = result.stdout.decode('utf-8', errors='replace')
                if status == 'ok':
                    status = 'runtime_error'
                    stderr = 'Program stdout was not valid UTF-8.\n' + stderr
        return result.stdout, ExecutionResult(
            status=status,
            stdout=stdout,
            stderr=stderr,
            duration_ms=round((time.monotonic() - started) * 1000),
            exit_code=exit_code,
        )

    def _remove(self, name: str) -> None:
        try:
            removed = self._control('container', 'rm', '--force', name)
            if not removed.returncode:
                return
            remaining = self._control('container', 'inspect', '--format={{.Id}}', name)
            if remaining.returncode and b'No such' in remaining.stderr:
                return
        except (OSError, subprocess.SubprocessError):
            pass
        _LOG.warning('Failed to confirm cleanup of sandbox container %s', name)
