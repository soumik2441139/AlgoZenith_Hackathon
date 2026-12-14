"""Optional Modal Sandboxes execution adapter implementing `SandboxRunner`.

Security & Execution Integrity Invariants:
  - Uses Modal's gVisor user-space kernel isolation with IRREVOCABLE `block_network=True`.
  - Runs the exact same trusted CodeDNA sandbox image & `/usr/local/lib/codedna-sandbox.py`
    launcher protocol (ELF verification, START_MARKER check, 16 KiB output caps, RLIMIT_*).
  - Enforces immutable digest-pinned image references (`@sha256:<64 hex>`) in production.
  - Genuinely bounded chunked output reading (stops at `limit + 1` bytes; never buffers unbounded stdout).
  - Enforces total wall-clock execution deadline INCLUDING sandbox startup overhead.
  - Explicit cleanup failure tracking (`cleanup_failures`, `last_cleanup_error`) if `terminate()` fails.
  - Persistent pre-admission execution spending control (monthly USD ceiling) before launching any sandbox.
  - Passes an explicit EMPTY environment (`env={}`) into every sandbox — zero secrets exposed.
  - Fails closed whenever credentials, digest policy, spending cap, or SDK checks fail.

NOTE: Phase A/A.1 tests exercise this adapter via mocked SDK factories only.
Live Modal sandbox execution requires a separately authorized Phase B staging run.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import struct
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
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
_DIGEST_REF_RE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")

# Modal Sandbox non-preemptible 3x rates (USD/sec)
MODAL_SB_CPU_USD_PER_SEC = 0.0000131 * 3.0
MODAL_SB_MEM_USD_PER_GIB_SEC = 0.00000222 * 3.0


def _infra_error(message: str) -> ExecutionResult:
    return ExecutionResult(status="infrastructure_error", stderr=message)


def _read_bounded_stream(stream: Any, limit: int, chunk_size: int = 4096) -> tuple[bytes, bool]:
    """Read at most `limit` bytes from a Modal/binary stream without ever buffering unbounded output.

    Supports:
      - File-like streams with `.read(n)` (reads in 4 KiB chunks and stops immediately on overflow)
      - Iterable chunk streams (e.g. Modal `StreamReader` yielding chunks/lines)
      - Direct `bytes` / `bytearray` / `str` objects in test doubles
    """
    if stream is None:
        return b"", False
    if isinstance(stream, (bytes, bytearray)):
        raw = bytes(stream)
        return raw[:limit], len(raw) > limit
    if isinstance(stream, str):
        raw = stream.encode("utf-8", errors="replace")
        return raw[:limit], len(raw) > limit

    buf = bytearray()
    overflowed = False
    read_fn = getattr(stream, "read", None)

    if callable(read_fn):
        # Attempt chunked read(n) first to guarantee bounded memory usage
        try:
            while True:
                remaining = (limit - len(buf)) + 1
                piece = read_fn(min(chunk_size, remaining))
                if not piece:
                    break
                raw_piece = piece.encode("utf-8", errors="replace") if isinstance(piece, str) else bytes(piece)
                if len(buf) + len(raw_piece) > limit:
                    take = max(0, limit - len(buf))
                    buf.extend(raw_piece[:take])
                    overflowed = True
                    break
                buf.extend(raw_piece)
            return bytes(buf), overflowed
        except TypeError:
            # Fallback for stream doubles whose read() takes zero arguments
            data = read_fn()
            raw = data.encode("utf-8", errors="replace") if isinstance(data, str) else bytes(data or b"")
            return raw[:limit], len(raw) > limit

    # Iterable chunk stream (Modal StreamReader protocol)
    try:
        for chunk in stream:
            raw_chunk = chunk.encode("utf-8", errors="replace") if isinstance(chunk, str) else bytes(chunk)
            if len(buf) + len(raw_chunk) > limit:
                take = max(0, limit - len(buf))
                buf.extend(raw_chunk[:take])
                overflowed = True
                break
            buf.extend(raw_chunk)
    except TypeError:
        pass
    return bytes(buf), overflowed


class ModalSpendGuard:
    """Persistent fail-closed monthly pre-admission spending guard for Modal Sandbox invocations."""

    def __init__(
        self,
        *,
        max_monthly_usd: float = 4.0,
        state_path: Path | None = None,
    ) -> None:
        self.max_monthly_usd = max(0.0, float(max_monthly_usd))
        self.state_path = state_path
        self._lock = threading.Lock()
        self._month = datetime.now(timezone.utc).strftime("%Y-%m")
        self._spent_usd = 0.0
        self._invocations = 0
        self._corrupt = False
        self._load()

    def _load(self) -> None:
        if not self.state_path or not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            self._month = str(data["month"])
            self._spent_usd = float(data["spent_usd"])
            self._invocations = int(data["invocations"])
            if self._spent_usd < 0 or self._invocations < 0 or not math.isfinite(self._spent_usd):
                raise ValueError("Invalid modal spend ledger values")
        except Exception:
            self._corrupt = True

    def _save(self) -> bool:
        if not self.state_path:
            return True
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "month": self._month,
                        "spent_usd": round(self._spent_usd, 8),
                        "invocations": self._invocations,
                    }
                ),
                encoding="utf-8",
            )
            tmp.replace(self.state_path)
            return True
        except Exception:
            self._corrupt = True
            return False

    def reserve(self, *, estimated_usd: float) -> tuple[bool, str]:
        with self._lock:
            if self._corrupt:
                return False, "Modal spend ledger is corrupt or unwritable (fail-closed)."
            cur_month = datetime.now(timezone.utc).strftime("%Y-%m")
            if cur_month != self._month:
                self._month = cur_month
                self._spent_usd = 0.0
                self._invocations = 0
            if self._spent_usd + estimated_usd > self.max_monthly_usd + 1e-12:
                return (
                    False,
                    f"Modal monthly execution ceiling reached (${self._spent_usd:.4f} / ${self.max_monthly_usd:.4f}).",
                )
            self._spent_usd = round(self._spent_usd + estimated_usd, 8)
            self._invocations += 1
            if not self._save():
                return False, "Failed to persist Modal spend reservation (fail-closed)."
            return True, "ok"

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "month": self._month,
                "spent_usd": self._spent_usd,
                "invocations": self._invocations,
                "max_monthly_usd": self.max_monthly_usd,
                "corrupt": self._corrupt,
            }


class ModalSandboxRunner:
    """Optional Modal Sandboxes runner (gVisor + `block_network=True`, fail-closed without creds/digest/budget)."""

    provider_name = "modal"

    def __init__(
        self,
        *,
        image_ref: str | None = None,
        token_id: str | None = None,
        token_secret: str | None = None,
        app_name: str | None = None,
        require_digest: bool | None = None,
        spend_guard: ModalSpendGuard | None = None,
        sandbox_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.image_ref = (
            image_ref
            or os.environ.get("CODEDNA_MODAL_SANDBOX_IMAGE")
            or os.environ.get("CODEDNA_SANDBOX_IMAGE", "")
        ).strip()
        self._token_id = (token_id if token_id is not None else os.environ.get("MODAL_TOKEN_ID", "")).strip()
        self._token_secret = (
            token_secret if token_secret is not None else os.environ.get("MODAL_TOKEN_SECRET", "")
        ).strip()
        self.app_name = (app_name or os.environ.get("CODEDNA_MODAL_APP_NAME", "codedna-sandbox")).strip()

        if require_digest is None:
            env_req = os.environ.get("CODEDNA_MODAL_REQUIRE_DIGEST", "").strip().lower()
            is_prod = os.environ.get("CODEDNA_ENV", "").strip().lower() == "production" or (
                os.environ.get("PAYG_MODE", "").strip().lower() in {"1", "true", "yes"}
            )
            self.require_digest = (env_req in {"1", "true", "yes"}) if env_req else is_prod
        else:
            self.require_digest = require_digest

        if spend_guard is not None:
            self.spend_guard = spend_guard
        else:
            ledger_path_raw = os.environ.get("CODEDNA_MODAL_SPEND_LEDGER_PATH", "").strip()
            max_usd = float(os.environ.get("CODEDNA_MODAL_MAX_MONTHLY_USD", "4.0"))
            self.spend_guard = ModalSpendGuard(
                max_monthly_usd=max_usd,
                state_path=Path(ledger_path_raw) if ledger_path_raw else None,
            )

        self._sandbox_factory = sandbox_factory
        self.invocation_count = 0
        self.cleanup_failures = 0
        self.last_cleanup_error: str | None = None

    def _has_credentials(self) -> bool:
        return bool(self._token_id and self._token_secret)

    def _image_valid(self) -> bool:
        if not self.image_ref:
            return False
        if self.require_digest and not _DIGEST_REF_RE.fullmatch(self.image_ref):
            return False
        return True

    def _sdk_installed(self) -> bool:
        if self._sandbox_factory is not None:
            return True
        try:
            import modal  # noqa: F401
            return True
        except ImportError:
            return False

    def available(self) -> bool:
        return (
            self._has_credentials()
            and self._image_valid()
            and self._sdk_installed()
            and not self.spend_guard.snapshot()["corrupt"]
        )

    def identity(self) -> str:
        if not self.available():
            return "modal-unavailable"
        return f"modal-gvisor:{self.image_ref}"

    def compile(self, source: str, timeout: float) -> tuple[bytes | None, ExecutionResult]:
        try:
            payload = source.encode("utf-8")
        except UnicodeEncodeError:
            return None, ExecutionResult(status="compile_error", stderr="Source must be valid UTF-8.")
        if len(payload) > SOURCE_LIMIT:
            return None, ExecutionResult(status="compile_error", stderr="Source exceeds byte limit.")
        artifact, result = self._sandbox("compile", payload, timeout)
        return (artifact if result.status == "ok" else None), result

    def run(self, artifact: bytes, stdin: str, timeout: float) -> ExecutionResult:
        input_bytes = stdin.encode("utf-8")
        if not 0 < len(artifact) <= ARTIFACT_LIMIT or len(input_bytes) > MAX_STDIN_BYTES:
            return _infra_error("Isolated execution input exceeds protocol limits.")
        payload = struct.pack("!I", len(artifact)) + artifact + input_bytes
        _, result = self._sandbox("run", payload, timeout)
        return result

    def _create_modal_sandbox(
        self,
        *,
        operation: str,
        memory_mib: int,
        timeout_seconds: int,
    ) -> Any:
        # Official Modal SDK binary stdin/stdout stream compatibility:
        # block_network=True (irrevocable loopback-only netstack), env={} (zero secrets)
        spec = {
            "command": ["/usr/bin/python3", "-I", "/usr/local/lib/codedna-sandbox.py", operation],
            "image_ref": self.image_ref,
            "app_name": self.app_name,
            "cpu": 1.0,
            "memory_mib": memory_mib,
            "timeout_seconds": timeout_seconds,
            "block_network": True,
            "env": {},
        }
        if self._sandbox_factory is not None:
            return self._sandbox_factory(**spec)

        import modal

        app = modal.App.lookup(self.app_name, create_if_missing=False)
        image = modal.Image.from_registry(self.image_ref)
        return modal.Sandbox.create(
            *spec["command"],
            app=app,
            image=image,
            cpu=spec["cpu"],
            memory=spec["memory_mib"],
            timeout=spec["timeout_seconds"],
            block_network=True,
            env={},
        )

    def _sandbox(self, operation: str, payload: bytes, timeout: float) -> tuple[bytes, ExecutionResult]:
        if not self._has_credentials():
            return b"", _infra_error("Modal sandbox credentials (MODAL_TOKEN_ID / MODAL_TOKEN_SECRET) are not configured.")
        if not self._image_valid():
            return b"", _infra_error(
                "Modal sandbox requires a valid immutable digest-pinned image reference (@sha256:...) in production."
            )
        if not self._sdk_installed():
            return b"", _infra_error("Modal Python SDK is not installed.")
        if not math.isfinite(timeout) or timeout <= 0:
            return b"", ExecutionResult(status="timeout")

        started = time.monotonic()
        bounded_timeout = max(1, min(60, math.ceil(timeout)))
        deadline = started + bounded_timeout
        compiling = operation == "compile"
        memory_mib = 512 if compiling else 128

        # Pre-admission spending reservation (conservative upper bound for this sandbox invocation)
        est_usd = (
            bounded_timeout * 1.0 * MODAL_SB_CPU_USD_PER_SEC
            + bounded_timeout * (memory_mib / 1024.0) * MODAL_SB_MEM_USD_PER_GIB_SEC
        )
        allowed, reason = self.spend_guard.reserve(estimated_usd=est_usd)
        if not allowed:
            return b"", _infra_error(f"Modal execution budget blocked: {reason}")

        stdout_limit = ARTIFACT_LIMIT if compiling else OUTPUT_LIMIT
        stderr_limit = OUTPUT_LIMIT + len(START_MARKER)

        sb = None
        try:
            sb = self._create_modal_sandbox(
                operation=operation,
                memory_mib=memory_mib,
                timeout_seconds=bounded_timeout,
            )
            self.invocation_count += 1

            # Enforce wall-clock deadline INCLUDING sandbox startup overhead
            if time.monotonic() >= deadline:
                return b"", ExecutionResult(
                    status="timeout",
                    stderr="Modal sandbox startup exhausted execution deadline.",
                    duration_ms=round((time.monotonic() - started) * 1000),
                )

            stdin_stream = getattr(sb, "stdin", None)
            if stdin_stream is not None:
                stdin_stream.write(payload)
                if hasattr(stdin_stream, "write_eof"):
                    stdin_stream.write_eof()
                if hasattr(stdin_stream, "drain"):
                    stdin_stream.drain()

            sb.wait()
            if time.monotonic() > deadline:
                return b"", ExecutionResult(
                    status="timeout",
                    stderr="Modal sandbox exceeded wall-clock deadline.",
                    duration_ms=round((time.monotonic() - started) * 1000),
                )

            returncode = getattr(sb, "returncode", None)
            raw_stdout, out_overflow = _read_bounded_stream(getattr(sb, "stdout", None), stdout_limit)
            raw_stderr, err_overflow = _read_bounded_stream(getattr(sb, "stderr", None), stderr_limit)

            if not raw_stderr.startswith(START_MARKER):
                return b"", _infra_error("Modal sandbox did not confirm that the isolated program started.")

            status: str | None = None
            if out_overflow or err_overflow:
                status = "output_limit"
            elif returncode is None:
                return b"", _infra_error("Modal sandbox ended without a verified exit code.")
            elif returncode == 137:
                status = "memory_limit"
            elif returncode == 124:
                status = "timeout"
            elif returncode == 125:
                return b"", _infra_error("Sandbox launcher failed while supervising the isolated program.")
            elif returncode == 0:
                if compiling and not raw_stdout.startswith(b"\x7fELF"):
                    return b"", _infra_error("Modal sandbox compiler did not produce an ELF executable artifact.")
                status = "ok"
            elif not compiling:
                status = "runtime_error"
            elif returncode == 1:
                status = "compile_error"
            elif returncode == 2:
                status = "output_limit"
            else:
                return b"", _infra_error("Modal sandbox compiler initialization failed.")

            stderr_text = raw_stderr[len(START_MARKER):].decode("utf-8", errors="replace")
            stdout_text = ""
            if not compiling:
                try:
                    stdout_text = raw_stdout.decode("utf-8")
                except UnicodeDecodeError:
                    stdout_text = raw_stdout.decode("utf-8", errors="replace")
                    if status == "ok":
                        status = "runtime_error"
                        stderr_text = "Program stdout was not valid UTF-8.\n" + stderr_text

            return raw_stdout, ExecutionResult(
                status=status,
                stdout=stdout_text,
                stderr=stderr_text,
                duration_ms=round((time.monotonic() - started) * 1000),
                exit_code=returncode,
            )
        except TimeoutError:
            return b"", ExecutionResult(
                status="timeout",
                duration_ms=round((time.monotonic() - started) * 1000),
            )
        except Exception as exc:
            _LOG.warning("Modal sandbox execution error: %s", exc)
            return b"", _infra_error(f"Modal sandbox control error: {exc}")
        finally:
            if sb is not None:
                try:
                    sb.terminate()
                except Exception as cleanup_exc:
                    self.cleanup_failures += 1
                    self.last_cleanup_error = str(cleanup_exc)[:300]
                    _LOG.error(
                        "CRITICAL: Failed to terminate Modal sandbox (cleanup_failures=%d): %s",
                        self.cleanup_failures,
                        cleanup_exc,
                    )
