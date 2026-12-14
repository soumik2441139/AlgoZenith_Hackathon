"""Optional Modal Sandboxes execution adapter implementing `SandboxRunner`.

Security & Isolation Invariants:
  - Uses Modal's gVisor user-space kernel isolation with IRREVOCABLE `block_network=True`.
  - Runs the exact same trusted CodeDNA sandbox image & `/usr/local/lib/codedna-sandbox.py`
    launcher protocol (ELF verification, START_MARKER check, 16 KiB output caps, RLIMIT_*).
  - Trusted reference, untrusted candidate, and every mutant execute in SEPARATE ephemeral
    sandboxes — never sharing a writable filesystem or process namespace.
  - Passes an explicit EMPTY environment (`env={}`) into every sandbox so database URLs,
    Modal tokens, Azure identities, and backend secrets are NEVER exposed to untrusted C++.
  - Guarantees `sandbox.terminate()` in a `finally` block on success, failure, or timeout.
  - Fails closed (`available() -> False`, `status='infrastructure_error'`) whenever Modal
    credentials (`MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`) or the `modal` SDK are absent.

NOTE: Phase A tests exercise this adapter exclusively through mocked SDK factories.
Live Modal sandbox execution requires a separately authorized staging phase.
"""

from __future__ import annotations

import logging
import math
import os
import struct
import time
from typing import Any, Callable

from .execution import (
    ARTIFACT_LIMIT,
    OUTPUT_LIMIT,
    SOURCE_LIMIT,
    START_MARKER,
)
from .inputs import MAX_STDIN_BYTES
from .models import ExecutionResult

_LOG = logging.getLogger(__name__)


def _infra_error(message: str) -> ExecutionResult:
    return ExecutionResult(status='infrastructure_error', stderr=message)


def _read_bounded(stream: Any, limit: int) -> tuple[bytes, bool]:
    """Read at most `limit` bytes from a Modal sandbox stream, detecting overflow."""
    if stream is None:
        return b'', False
    if isinstance(stream, (bytes, bytearray)):
        raw = bytes(stream)
        return raw[:limit], len(raw) > limit
    if isinstance(stream, str):
        raw = stream.encode('utf-8', errors='replace')
        return raw[:limit], len(raw) > limit

    buf = bytearray()
    overflowed = False
    read_fn = getattr(stream, 'read', None)
    if callable(read_fn):
        data = read_fn()
        if isinstance(data, str):
            raw = data.encode('utf-8', errors='replace')
        else:
            raw = bytes(data or b'')
        if len(raw) > limit:
            overflowed = True
            buf.extend(raw[:limit])
        else:
            buf.extend(raw)
        return bytes(buf), overflowed
    return b'', False


class ModalSandboxRunner:
    """Optional Modal Sandboxes runner (gVisor + `block_network=True`, fail-closed without creds)."""

    def __init__(
        self,
        *,
        image_ref: str | None = None,
        token_id: str | None = None,
        token_secret: str | None = None,
        app_name: str | None = None,
        sandbox_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.image_ref = (
            image_ref
            or os.environ.get('CODEDNA_MODAL_SANDBOX_IMAGE')
            or os.environ.get('CODEDNA_SANDBOX_IMAGE', 'ghcr.io/soumik2441139/codedna-sandbox:local')
        ).strip()
        self._token_id = (token_id if token_id is not None else os.environ.get('MODAL_TOKEN_ID', '')).strip()
        self._token_secret = (
            token_secret if token_secret is not None else os.environ.get('MODAL_TOKEN_SECRET', '')
        ).strip()
        self.app_name = (app_name or os.environ.get('CODEDNA_MODAL_APP_NAME', 'codedna-sandbox')).strip()
        self._sandbox_factory = sandbox_factory

    def _has_credentials(self) -> bool:
        return bool(self._token_id and self._token_secret)

    def _sdk_installed(self) -> bool:
        if self._sandbox_factory is not None:
            return True
        try:
            import modal  # noqa: F401
            return True
        except ImportError:
            return False

    def available(self) -> bool:
        return self._has_credentials() and self._sdk_installed() and bool(self.image_ref)

    def identity(self) -> str:
        if not self.available():
            return 'modal-unavailable'
        return f'modal-gvisor:{self.image_ref}'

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
            return _infra_error('Isolated execution input exceeds protocol limits.')
        payload = struct.pack('!I', len(artifact)) + artifact + input_bytes
        _, result = self._sandbox('run', payload, timeout)
        return result

    def _create_modal_sandbox(
        self,
        *,
        operation: str,
        memory_mib: int,
        timeout_seconds: int,
    ) -> Any:
        # Strict zero-secret sandbox specification:
        # - block_network=True (irrevocable loopback-only netstack)
        # - env={} (no DB, Modal, Azure, or AI secrets ever passed in)
        spec = {
            'command': ['/usr/bin/python3', '-I', '/usr/local/lib/codedna-sandbox.py', operation],
            'image_ref': self.image_ref,
            'app_name': self.app_name,
            'cpu': 1.0,
            'memory_mib': memory_mib,
            'timeout_seconds': timeout_seconds,
            'block_network': True,
            'env': {},
        }
        if self._sandbox_factory is not None:
            return self._sandbox_factory(**spec)

        import modal

        app = modal.App.lookup(self.app_name, create_if_missing=False)
        image = modal.Image.from_registry(self.image_ref)
        return modal.Sandbox.create(
            *spec['command'],
            app=app,
            image=image,
            cpu=spec['cpu'],
            memory=spec['memory_mib'],
            timeout=spec['timeout_seconds'],
            block_network=True,
            env={},
        )

    def _sandbox(self, operation: str, payload: bytes, timeout: float) -> tuple[bytes, ExecutionResult]:
        if not self._has_credentials():
            return b'', _infra_error('Modal sandbox credentials (MODAL_TOKEN_ID / MODAL_TOKEN_SECRET) are not configured.')
        if not self._sdk_installed():
            return b'', _infra_error('Modal Python SDK is not installed.')
        if not math.isfinite(timeout) or timeout <= 0:
            return b'', ExecutionResult(status='timeout')

        started = time.monotonic()
        compiling = operation == 'compile'
        memory_mib = 512 if compiling else 128
        bounded_timeout = max(1, min(60, math.ceil(timeout)))
        stdout_limit = ARTIFACT_LIMIT if compiling else OUTPUT_LIMIT
        stderr_limit = OUTPUT_LIMIT + len(START_MARKER)

        sb = None
        try:
            sb = self._create_modal_sandbox(
                operation=operation,
                memory_mib=memory_mib,
                timeout_seconds=bounded_timeout,
            )

            stdin_stream = getattr(sb, 'stdin', None)
            if stdin_stream is not None:
                stdin_stream.write(payload)
                if hasattr(stdin_stream, 'write_eof'):
                    stdin_stream.write_eof()
                if hasattr(stdin_stream, 'drain'):
                    stdin_stream.drain()

            sb.wait()
            returncode = getattr(sb, 'returncode', None)
            raw_stdout, out_overflow = _read_bounded(getattr(sb, 'stdout', None), stdout_limit)
            raw_stderr, err_overflow = _read_bounded(getattr(sb, 'stderr', None), stderr_limit)

            if not raw_stderr.startswith(START_MARKER):
                return b'', _infra_error('Modal sandbox did not confirm that the isolated program started.')

            status: str | None = None
            if out_overflow or err_overflow:
                status = 'output_limit'
            elif returncode is None:
                return b'', _infra_error('Modal sandbox ended without a verified exit code.')
            elif returncode == 137:
                status = 'memory_limit'
            elif returncode == 124:
                status = 'timeout'
            elif returncode == 125:
                return b'', _infra_error('Sandbox launcher failed while supervising the isolated program.')
            elif returncode == 0:
                if compiling and not raw_stdout.startswith(b'\x7fELF'):
                    return b'', _infra_error('Modal sandbox compiler did not produce an ELF executable artifact.')
                status = 'ok'
            elif not compiling:
                status = 'runtime_error'
            elif returncode == 1:
                status = 'compile_error'
            elif returncode == 2:
                status = 'output_limit'
            else:
                return b'', _infra_error('Modal sandbox compiler initialization failed.')

            stderr_text = raw_stderr[len(START_MARKER):].decode('utf-8', errors='replace')
            stdout_text = ''
            if not compiling:
                try:
                    stdout_text = raw_stdout.decode('utf-8')
                except UnicodeDecodeError:
                    stdout_text = raw_stdout.decode('utf-8', errors='replace')
                    if status == 'ok':
                        status = 'runtime_error'
                        stderr_text = 'Program stdout was not valid UTF-8.\n' + stderr_text

            return raw_stdout, ExecutionResult(
                status=status,
                stdout=stdout_text,
                stderr=stderr_text,
                duration_ms=round((time.monotonic() - started) * 1000),
                exit_code=returncode,
            )
        except TimeoutError:
            return b'', ExecutionResult(
                status='timeout',
                duration_ms=round((time.monotonic() - started) * 1000),
            )
        except Exception as exc:
            _LOG.warning('Modal sandbox execution error: %s', exc)
            return b'', _infra_error(f'Modal sandbox control error: {exc}')
        finally:
            if sb is not None:
                try:
                    sb.terminate()
                except Exception as cleanup_exc:
                    _LOG.warning('Failed to terminate Modal sandbox cleanly: %s', cleanup_exc)
