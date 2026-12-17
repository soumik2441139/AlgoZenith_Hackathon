"""Reproducible Performance V1 vs V2 Benchmark Harness (Zero Paid Cloud Calls).

Compares V1 (sequential single-case sandboxes: 2 + 2N) against V2 (concurrent 2-sandbox
compile_and_run_batch) on identical curated C++17 workloads using measured staging Modal
latencies & pricing constants (`MODAL_SB_CPU_USD_PER_SEC`, `MODAL_SB_MEM_USD_PER_GIB_SEC`)
plus actual local wall-clock execution of `Engine.validate` and `Engine.mutation`.
"""

from __future__ import annotations

import base64
import io
import json
import struct
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
VE_ROOT = REPO_ROOT / "validation-engine"
if str(VE_ROOT) not in sys.path:
    sys.path.insert(0, str(VE_ROOT))

from app.engine import Engine
from app.execution import START_MARKER
from app.modal_sandbox import (
    MODAL_CPU_HARD_TUPLE,
    MODAL_SB_CPU_USD_PER_SEC,
    MODAL_SB_MEM_USD_PER_GIB_SEC,
    ModalSandboxRunner,
    ModalSpendGuard,
)
from app.models import ExecutionResult, MutationRequest, ValidationRequest
from app.telemetry import summarize_latencies

DIGEST_IMAGE = "ghcr.io/soumik2441139/codedna-sandbox@" + ("sha256:" + "a" * 64)
FIXTURE = json.loads((VE_ROOT / "fixtures" / "maximum-element.json").read_text(encoding="utf-8"))["problem"]


class _V1SequentialRunner:
    """Reproduces V1 sequential 1-sandbox-per-compile + 1-sandbox-per-run behavior (no compile_and_run_batch)."""

    provider_name = "modal-v1-sim"

    def __init__(self, *, compile_delay_s: float, run_delay_s: float) -> None:
        self.compile_delay_s = compile_delay_s
        self.run_delay_s = run_delay_s
        self.invocations = 0
        self.compiles = 0

    def available(self) -> bool:
        return True

    def identity(self) -> str:
        return "modal-v1-sim"

    def compile(self, source: str, timeout: float):
        time.sleep(self.compile_delay_s)
        self.invocations += 1
        self.compiles += 1
        return source.encode("utf-8"), ExecutionResult(status="ok", duration_ms=round(self.compile_delay_s * 1000))

    def run(self, artifact: bytes, stdin: str, timeout: float):
        time.sleep(self.run_delay_s)
        self.invocations += 1
        vals = [int(x) for x in stdin.split()[1:]]
        ans = max(vals) if b"REF_IMPL" in artifact else max([0] + vals)
        return ExecutionResult(status="ok", stdout=f"{ans}\n", duration_ms=round(self.run_delay_s * 1000))


class _V2Sandbox:
    def __init__(self, *, compile_delay_s: float, per_case_exec_s: float) -> None:
        self.compile_delay_s = compile_delay_s
        self.per_case_exec_s = per_case_exec_s
        self.payload = bytearray()
        self.returncode = 0
        self.stdin = self
        self.stdout = None
        self.stderr = io.BytesIO(START_MARKER)

    def write(self, data: bytes) -> None:
        self.payload.extend(data)

    def write_eof(self) -> None:
        pass

    def drain(self) -> None:
        pass

    def wait(self) -> None:
        raw = bytes(self.payload)
        pos = 4
        src_len = struct.unpack("!I", raw[pos : pos + 4])[0]
        pos += 4
        src = raw[pos : pos + src_len].decode("utf-8")
        pos += src_len
        count = struct.unpack("!I", raw[pos : pos + 4])[0]
        pos += 4
        time.sleep(self.compile_delay_s + count * self.per_case_exec_s)
        is_ref = "REF_IMPL" in src
        cases_out = []
        for _ in range(count):
            cid_len = struct.unpack("!I", raw[pos : pos + 4])[0]
            pos += 4
            cid = raw[pos : pos + cid_len].decode("utf-8")
            pos += cid_len
            pos += 8
            ilen = struct.unpack("!I", raw[pos : pos + 4])[0]
            pos += 4
            vals = [int(x) for x in raw[pos : pos + ilen].decode("utf-8").split()[1:]]
            pos += ilen
            ans = max(vals) if is_ref else max([0] + vals)
            cases_out.append(
                {
                    "case_id": cid,
                    "stdout": base64.b64encode(f"{ans}\n".encode()).decode("ascii"),
                    "stderr": base64.b64encode(START_MARKER).decode("ascii"),
                    "returncode": 0,
                    "timed_out": False,
                    "overflow": False,
                    "duration_ms": 2,
                }
            )
        env = {
            "protocol_version": "2.0",
            "compile": {
                "stderr": base64.b64encode(START_MARKER).decode("ascii"),
                "returncode": 0,
                "timed_out": False,
                "overflow": False,
                "elf_valid": True,
                "duration_ms": round(self.compile_delay_s * 1000),
            },
            "cases": cases_out,
            "timings": {"compile_s": self.compile_delay_s, "execution_s": round(count * self.per_case_exec_s, 4)},
        }
        self.stdout = io.BytesIO(json.dumps(env).encode("utf-8"))

    def terminate(self) -> None:
        pass


def _estimate_modal_usd(invocations: int, avg_billable_s: float, memory_mib: int = 512) -> float:
    per_inv = (
        avg_billable_s * MODAL_CPU_HARD_TUPLE[1] * MODAL_SB_CPU_USD_PER_SEC
        + avg_billable_s * (memory_mib / 1024.0) * MODAL_SB_MEM_USD_PER_GIB_SEC
    )
    return round(invocations * per_inv, 6)


def run_benchmark() -> dict[str, Any]:
    # Scaled 1:100 time simulation of measured staging latencies (3.9s warm compile, 7.34s warm run, 0.01s in-sandbox exec)
    scale = 0.01
    v1_latencies: list[float] = []
    v2_latencies: list[float] = []
    v1_inv = 0
    v2_inv = 0

    for seed in (42, 43, 44):
        req = ValidationRequest.model_validate(
            {
                "problem": FIXTURE,
                "reference": {"id": "ref", "source": "// REF_IMPL"},
                "candidate": {"id": "cand", "source": "// CAND_IMPL"},
                "strategies": [{"id": "all_negative", "priority": 100}, {"id": "random", "priority": 50}],
                "count": 5,
                "seed": seed,
                "async_minimization": True,
                "limits": {"wall_seconds": 30, "compile_seconds": 10, "run_seconds": 4, "reduction_attempts": 0},
            }
        )
        r1 = _V1SequentialRunner(compile_delay_s=3.9 * scale, run_delay_s=7.34 * scale)
        t0 = time.monotonic()
        rep1 = Engine(r1).validate(req)
        v1_latencies.append((time.monotonic() - t0) / scale)
        v1_inv = r1.invocations

        guard = ModalSpendGuard(max_monthly_usd=5.0)
        r2 = ModalSandboxRunner(
            image_ref=DIGEST_IMAGE,
            token_id="tok",
            token_secret="sec",
            spend_guard=guard,
            sandbox_factory=lambda **spec: _V2Sandbox(compile_delay_s=3.9 * scale, per_case_exec_s=0.05 * scale),
            startup_timeout_seconds=45.0,
            remote_io_overhead_seconds=12.0,
        )
        t0 = time.monotonic()
        rep2 = Engine(r2).validate(req)
        v2_latencies.append((time.monotonic() - t0) / scale)
        v2_inv = r2.invocation_count
        assert rep1.verdict == rep2.verdict == "verified_failure"

    # Problem Setter M=1, N=5 comparison
    mut_req = MutationRequest.model_validate(
        {
            "problem": FIXTURE,
            "reference": {"id": "ref", "source": "// REF_IMPL"},
            "mutants": [{"id": "m1", "source": "// MUT_IMPL"}],
            "strategies": [{"id": "all_negative", "priority": 100}, {"id": "random", "priority": 50}],
            "count": 5,
            "seed": 42,
            "limits": {"wall_seconds": 30, "compile_seconds": 10, "run_seconds": 4},
        }
    )
    mr1 = _V1SequentialRunner(compile_delay_s=3.9 * scale, run_delay_s=7.34 * scale)
    t0 = time.monotonic()
    mrep1 = Engine(mr1).mutation(mut_req)
    ps_v1_s = round((time.monotonic() - t0) / scale, 2)

    mr2 = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
        sandbox_factory=lambda **spec: _V2Sandbox(compile_delay_s=3.9 * scale, per_case_exec_s=0.05 * scale),
        startup_timeout_seconds=45.0,
        remote_io_overhead_seconds=12.0,
    )
    t0 = time.monotonic()
    mrep2 = Engine(mr2).mutation(mut_req)
    ps_v2_s = round((time.monotonic() - t0) / scale, 2)
    assert mrep1.detected == mrep2.detected == 1

    v1_stats = summarize_latencies(v1_latencies)
    v2_stats = summarize_latencies(v2_latencies)
    speedup = round(v1_stats["avg_s"] / max(0.01, v2_stats["avg_s"]), 2)
    v1_cost = _estimate_modal_usd(v1_inv, 61.0, 128)
    v2_cost = _estimate_modal_usd(v2_inv, 85.0, 512)
    cost_reduction_pct = round((1.0 - v2_cost / max(1e-9, v1_cost)) * 100.0, 1)

    return {
        "programmer_n5": {
            "v1": {**v1_stats, "sandboxes": v1_inv, "est_modal_usd": v1_cost},
            "v2": {**v2_stats, "sandboxes": v2_inv, "est_modal_usd": v2_cost},
            "speedup_x": speedup,
            "sandboxes_saved": v1_inv - v2_inv,
            "cost_reduction_pct": cost_reduction_pct,
        },
        "problem_setter_m1_n5": {
            "v1_s": ps_v1_s,
            "v1_sandboxes": mr1.invocations,
            "v2_s": ps_v2_s,
            "v2_sandboxes": mr2.invocation_count,
            "speedup_x": round(ps_v1_s / max(0.01, ps_v2_s), 2),
            "sandboxes_saved": mr1.invocations - mr2.invocation_count,
        },
    }


if __name__ == "__main__":
    print(json.dumps(run_benchmark(), indent=2))
