"""Versioned Batch Execution Protocol (v2.0) shared across Docker and Modal runners.

Compiles one C++17 source file once inside an ephemeral isolated sandbox, then runs
each testcase in a fresh isolated child process (independent address space, RLIMITs,
per-case SIGKILL timeout, and 16 KiB stdout/stderr caps).
"""

from __future__ import annotations

import base64
import json
import struct
from dataclasses import dataclass, field
from typing import Any

from .execution import OUTPUT_LIMIT, SOURCE_LIMIT, START_MARKER
from .inputs import MAX_STDIN_BYTES
from .models import ExecutionResult

BATCH_PROTOCOL_VERSION = "2.0"
BATCH_MAGIC = b"CDB2"
MAX_BATCH_CASES = 64


@dataclass(frozen=True)
class BatchCaseInput:
    case_id: str
    stdin: str
    timeout_seconds: float


@dataclass
class BatchExecutionOutcome:
    compile_result: ExecutionResult
    case_results: list[ExecutionResult] = field(default_factory=list)
    protocol_version: str = BATCH_PROTOCOL_VERSION
    timings: dict[str, float] = field(default_factory=dict)


def _infra_error(message: str) -> ExecutionResult:
    return ExecutionResult(status="infrastructure_error", stderr=message)


def encode_compile_and_run_payload(source: str, cases: list[BatchCaseInput]) -> tuple[bytes | None, str | None]:
    """Encode a C++17 source + batch of test inputs into binary CDB2 wire format."""
    if not cases:
        return None, "Batch requires at least one testcase."
    if len(cases) > MAX_BATCH_CASES:
        return None, f"Batch size {len(cases)} exceeds maximum {MAX_BATCH_CASES}."
    try:
        src_bytes = source.encode("utf-8")
    except UnicodeEncodeError:
        return None, "Source must be valid UTF-8."
    if len(src_bytes) > SOURCE_LIMIT:
        return None, "Source exceeds byte limit."

    parts: list[bytes] = [BATCH_MAGIC, struct.pack("!I", len(src_bytes)), src_bytes, struct.pack("!I", len(cases))]
    for item in cases:
        cid_bytes = item.case_id.encode("utf-8")
        if len(cid_bytes) > 128:
            return None, "Case ID exceeds protocol length limit."
        stdin_bytes = item.stdin.encode("utf-8")
        if len(stdin_bytes) > MAX_STDIN_BYTES:
            return None, "Testcase stdin exceeds protocol byte limit."
        parts.append(struct.pack("!I", len(cid_bytes)))
        parts.append(cid_bytes)
        parts.append(struct.pack("!d", float(item.timeout_seconds)))
        parts.append(struct.pack("!I", len(stdin_bytes)))
        parts.append(stdin_bytes)
    return b"".join(parts), None


def _decode_compile_entry(entry: Any) -> ExecutionResult:
    if not isinstance(entry, dict):
        return _infra_error("Batch protocol error: compile entry was not an object.")
    try:
        raw_err = base64.b64decode(entry.get("stderr", ""), validate=True)
    except (ValueError, TypeError):
        return _infra_error("Batch protocol error: compile stderr was not valid base64.")
    raw_err = raw_err[: OUTPUT_LIMIT + len(START_MARKER)]
    if not raw_err.startswith(START_MARKER):
        return _infra_error("Batch sandbox did not confirm that the isolated compiler started.")
    stderr_text = raw_err[len(START_MARKER):].decode("utf-8", errors="replace")
    returncode = entry.get("returncode")
    timed_out = bool(entry.get("timed_out"))
    overflow = bool(entry.get("overflow"))
    elf_valid = bool(entry.get("elf_valid"))
    duration_ms = int(entry.get("duration_ms") or 0)

    if overflow:
        status = "output_limit"
    elif timed_out or returncode == 124:
        status = "timeout"
    elif returncode == 137:
        status = "memory_limit"
    elif returncode == 125:
        return _infra_error("Batch sandbox launcher failed while supervising compilation.")
    elif returncode == 0:
        if not elf_valid:
            return _infra_error("Batch sandbox compiler did not produce a valid ELF executable.")
        status = "ok"
    elif returncode == 1:
        status = "compile_error"
    elif returncode == 2:
        status = "output_limit"
    else:
        return _infra_error(f"Batch sandbox compiler initialization failed (exit={returncode}).")

    return ExecutionResult(
        status=status,
        stdout="",
        stderr=stderr_text,
        duration_ms=duration_ms,
        exit_code=returncode if isinstance(returncode, int) else None,
    )


def _decode_case_entry(entry: Any) -> ExecutionResult:
    if not isinstance(entry, dict):
        return _infra_error("Batch protocol error: case entry was not an object.")
    try:
        raw_out = base64.b64decode(entry.get("stdout", ""), validate=True)
        raw_err = base64.b64decode(entry.get("stderr", ""), validate=True)
    except (ValueError, TypeError):
        return _infra_error("Batch protocol error: case output was not valid base64.")

    out_overflow = bool(entry.get("overflow")) or len(raw_out) > OUTPUT_LIMIT
    err_overflow = len(raw_err) > (OUTPUT_LIMIT + len(START_MARKER))
    raw_out = raw_out[:OUTPUT_LIMIT]
    raw_err = raw_err[: OUTPUT_LIMIT + len(START_MARKER)]
    returncode = entry.get("returncode")
    timed_out = bool(entry.get("timed_out"))
    duration_ms = int(entry.get("duration_ms") or 0)

    if not raw_err.startswith(START_MARKER):
        return _infra_error("Batch case did not confirm that the isolated child process started.")

    if out_overflow or err_overflow:
        status = "output_limit"
    elif timed_out or returncode == 124:
        status = "timeout"
    elif returncode is None:
        return _infra_error("Batch case ended without a verified exit code.")
    elif returncode == 137:
        status = "memory_limit"
    elif returncode == 125:
        return _infra_error("Batch sandbox launcher failed while supervising the isolated child process.")
    elif returncode == 0:
        status = "ok"
    else:
        status = "runtime_error"

    stderr_text = raw_err[len(START_MARKER):].decode("utf-8", errors="replace")
    try:
        stdout_text = raw_out.decode("utf-8")
    except UnicodeDecodeError:
        stdout_text = raw_out.decode("utf-8", errors="replace")
        if status == "ok":
            status = "runtime_error"
            stderr_text = "Program stdout was not valid UTF-8.\n" + stderr_text

    return ExecutionResult(
        status=status,
        stdout=stdout_text,
        stderr=stderr_text,
        duration_ms=duration_ms,
        exit_code=returncode if isinstance(returncode, int) else None,
    )


def decode_compile_and_run_envelope(
    raw_stdout: bytes,
    expected_cases: int,
) -> BatchExecutionOutcome:
    """Decode and validate a v2.0 compile_and_run_batch JSON envelope."""
    try:
        envelope = json.loads(raw_stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        err = _infra_error(f"Batch protocol error: malformed JSON envelope ({exc}).")
        return BatchExecutionOutcome(compile_result=err, case_results=[])

    if not isinstance(envelope, dict) or envelope.get("protocol_version") != BATCH_PROTOCOL_VERSION:
        err = _infra_error("Batch protocol error: unsupported or missing protocol_version.")
        return BatchExecutionOutcome(compile_result=err, case_results=[])

    compile_res = _decode_compile_entry(envelope.get("compile"))
    raw_timings = envelope.get("timings")
    timings = {str(k): float(v) for k, v in raw_timings.items()} if isinstance(raw_timings, dict) else {}

    if compile_res.status != "ok":
        return BatchExecutionOutcome(compile_result=compile_res, case_results=[], timings=timings)

    raw_cases = envelope.get("cases")
    if not isinstance(raw_cases, list) or len(raw_cases) != expected_cases:
        err = _infra_error(
            f"Batch protocol error: expected {expected_cases} case results, received "
            f"{len(raw_cases) if isinstance(raw_cases, list) else 'non-list'}."
        )
        return BatchExecutionOutcome(
            compile_result=compile_res,
            case_results=[err for _ in range(expected_cases)],
            timings=timings,
        )

    decoded = [_decode_case_entry(item) for item in raw_cases]
    return BatchExecutionOutcome(compile_result=compile_res, case_results=decoded, timings=timings)
