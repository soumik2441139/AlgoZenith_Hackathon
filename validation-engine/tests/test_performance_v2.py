"""Comprehensive Performance V2 tests: Telemetry, 2-Sandbox Batch Protocol, TestGen V2, Async Minimization."""

from __future__ import annotations

import base64
import io
import json
import struct
import subprocess
import sys
import time
from pathlib import Path

from app.batch_protocol import (
    BATCH_PROTOCOL_VERSION,
    BatchCaseInput,
    decode_compile_and_run_envelope,
    encode_compile_and_run_payload,
)
from app.engine import Engine
from app.execution import START_MARKER
from app.modal_sandbox import ModalSandboxRunner, ModalSpendGuard
from app.modal_wire import WIRE_COMPILE_AND_RUN_BATCH_WRAPPER
from app.models import GenerateRequest, MutationRequest, ValidationRequest
from app.telemetry import percentile, summarize_latencies
from app.test_generation import generate_v2, normalize_case_hash

DIGEST_IMAGE = "ghcr.io/soumik2441139/codedna-sandbox@" + ("sha256:" + "a" * 64)
FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "maximum-element.json"


def _max_problem():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["problem"]


def test_phase1_telemetry_percentiles_and_summary():
    assert percentile([1.0, 2.0, 3.0, 4.0, 5.0], 50) == 3.0
    assert percentile([1.0, 2.0, 3.0, 4.0, 5.0], 95) == 4.8
    stats = summarize_latencies([2.0, 4.0, 6.0, 8.0])
    assert stats["count"] == 4.0
    assert stats["avg_s"] == 5.0
    assert stats["p50_s"] == 5.0


def test_phase2_compile_and_run_batch_wrapper_compiles_once_and_isolates_children(tmp_path):
    """Real subprocess execution of WIRE_COMPILE_AND_RUN_BATCH_WRAPPER: compiles once, isolates TLE/crash/flood."""
    fake_launcher = tmp_path / "fake_launcher.py"
    compile_counter = tmp_path / "compile_count.txt"
    fake_launcher.write_text(
        "import pathlib, struct, sys, time\n"
        "op = sys.argv[1]\n"
        "data = sys.stdin.buffer.read()\n"
        "sys.stderr.buffer.write(b'CodeDNA sandbox child started\\n')\n"
        "sys.stderr.buffer.flush()\n"
        "if op == 'compile':\n"
        f"    p = pathlib.Path({str(compile_counter)!r})\n"
        "    p.write_text(str(int(p.read_text()) + 1) if p.exists() else '1')\n"
        "    sys.stdout.buffer.write(b'\\x7fELF' + data)\n"
        "    sys.stdout.buffer.flush()\n"
        "else:\n"
        "    art_len = struct.unpack('!I', data[:4])[0]\n"
        "    inp = data[4 + art_len:].decode('utf-8')\n"
        "    if inp == 'slow':\n"
        "        while True: time.sleep(0.05)\n"
        "    elif inp == 'crash':\n"
        "        sys.exit(11)\n"
        "    elif inp == 'flood':\n"
        "        sys.stdout.buffer.write(b'X' * 30000)\n"
        "        sys.stdout.buffer.flush()\n"
        "    else:\n"
        "        sys.stdout.buffer.write(('ok:' + inp).encode('utf-8'))\n"
        "        sys.stdout.buffer.flush()\n",
        encoding="utf-8",
    )

    cases = [
        BatchCaseInput("c1", "fast1", 1.0),
        BatchCaseInput("c2", "slow", 0.3),
        BatchCaseInput("c3", "crash", 1.0),
        BatchCaseInput("c4", "flood", 1.0),
        BatchCaseInput("c5", "fast2", 1.0),
    ]
    payload, err = encode_compile_and_run_payload("int main(){return 0;}", cases)
    assert err is None and payload is not None

    proc = subprocess.run(
        [sys.executable, "-I", "-c", WIRE_COMPILE_AND_RUN_BATCH_WRAPPER, str(fake_launcher), "5.0", "5.0", "10.0"],
        input=payload,
        capture_output=True,
        timeout=15.0,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stderr.startswith(START_MARKER)
    # Compiled EXACTLY ONCE for all 5 cases
    assert compile_counter.read_text() == "1"

    outcome = decode_compile_and_run_envelope(proc.stdout, len(cases))
    assert outcome.protocol_version == BATCH_PROTOCOL_VERSION
    assert outcome.compile_result.status == "ok"
    assert len(outcome.case_results) == 5
    assert outcome.case_results[0].status == "ok" and outcome.case_results[0].stdout == "ok:fast1"
    assert outcome.case_results[1].status == "timeout"
    assert outcome.case_results[2].status == "runtime_error" and outcome.case_results[2].exit_code == 11
    assert outcome.case_results[3].status == "output_limit"
    assert outcome.case_results[4].status == "ok" and outcome.case_results[4].stdout == "ok:fast2"


def test_phase2_malformed_batch_envelope_is_infrastructure_error_never_candidate_failure():
    outcome = decode_compile_and_run_envelope(b"not-json-at-all", expected_cases=3)
    assert outcome.compile_result.status == "infrastructure_error"
    assert "protocol error" in outcome.compile_result.stderr.lower()


def test_phase2_and_phase4_engine_validate_uses_exactly_two_concurrent_isolated_sandboxes():
    """Ordinary V2 differential validation uses EXACTLY 2 sandboxes (Sandbox A Ref + Sandbox B Cand) concurrently."""

    class _V2FakeSandbox:
        def __init__(self, delay: float = 0.2) -> None:
            self.delay = delay
            self.payload = bytearray()
            self.terminated = False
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
            time.sleep(self.delay)
            raw = bytes(self.payload)
            assert raw[:4] == b"CDB2"
            pos = 4
            src_len = struct.unpack("!I", raw[pos : pos + 4])[0]
            pos += 4
            src = raw[pos : pos + src_len].decode("utf-8")
            pos += src_len
            count = struct.unpack("!I", raw[pos : pos + 4])[0]
            pos += 4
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
                inp = raw[pos : pos + ilen].decode("utf-8")
                pos += ilen
                vals = [int(x) for x in inp.split()[1:]]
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
                    "duration_ms": 10,
                },
                "cases": cases_out,
                "timings": {"compile_s": 0.01, "execution_s": 0.01},
            }
            self.stdout = io.BytesIO(json.dumps(env).encode("utf-8"))

        def terminate(self) -> None:
            self.terminated = True

    specs: list[dict] = []
    sandboxes: list[_V2FakeSandbox] = []

    def factory(**spec):
        specs.append(spec)
        sb = _V2FakeSandbox(delay=0.22)
        sandboxes.append(sb)
        return sb

    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
        sandbox_factory=factory,
        startup_timeout_seconds=45.0,
        remote_io_overhead_seconds=12.0,
    )
    req = ValidationRequest.model_validate(
        {
            "problem": _max_problem(),
            "reference": {"id": "ref", "source": "// REF_IMPL"},
            "candidate": {"id": "cand", "source": "// CAND_IMPL"},
            "strategies": [{"id": "all_negative", "priority": 100}, {"id": "random", "priority": 50}],
            "count": 5,
            "seed": 42,
            "async_minimization": True,
            "validation_profile": "fast",
            "limits": {"wall_seconds": 30, "compile_seconds": 10, "run_seconds": 4},
        }
    )

    t0 = time.monotonic()
    report = Engine(runner).validate(req)
    elapsed = time.monotonic() - t0

    assert report.complete is True
    assert report.verdict == "verified_failure"
    assert report.minimization_status == "pending"
    assert report.counterexample is not None
    assert report.counterexample.original.case.stdin == report.counterexample.reduced.case.stdin
    assert report.validation_profile == "fast"
    assert report.metrics is not None
    assert report.metrics["sandbox_invocations"] == 2
    assert report.metrics["compilation_count"] == 2
    # EXACTLY 2 sandboxes (1 Reference, 1 Candidate) with zero shared state and concurrent execution (< 0.42s)
    assert len(specs) == 2
    assert all(s["operation"] == "compile_and_run_batch" for s in specs)
    assert all(s["block_network"] is True and s["env"] == {} for s in specs)
    assert all(sb.terminated for sb in sandboxes)
    assert elapsed < 0.42


def test_phase3_test_generation_reproducibility_dedup_and_profiles():
    assert normalize_case_hash("3\r\n-1 -2 -3  \r\n\n") == normalize_case_hash("3\n-1 -2 -3\n")
    assert normalize_case_hash("3\n-1 -2 -3\n") != normalize_case_hash("3\n-1 -3 -2\n")

    req = GenerateRequest.model_validate(
        {
            "problem": _max_problem(),
            "strategies": [{"id": "random", "priority": 100}],
            "count": 20,
            "seed": 123,
        }
    )
    fast_suite, fast_meta = generate_v2(
        req, profile="fast", historical_mistake_categories=["incorrect_initialization"]
    )
    fast_suite_2, _ = generate_v2(
        req, profile="fast", historical_mistake_categories=["incorrect_initialization"]
    )
    thorough_suite, thorough_meta = generate_v2(req, profile="thorough")

    # 100% seed reproducibility
    assert [c.stdin for c in fast_suite.cases] == [c.stdin for c in fast_suite_2.cases]
    # FAST caps at 8 and boosts all_negative ahead of random from historical mistake category
    assert len(fast_suite.cases) <= 8
    assert fast_meta["profile"] == "fast"
    assert fast_meta["exhaustive"] is False
    assert "all_negative" in fast_meta["strategies_used"]
    assert fast_meta["strategies_used"].index("all_negative") < fast_meta["strategies_used"].index("random")
    # THOROUGH generates broader suite
    assert len(thorough_suite.cases) > len(fast_suite.cases)
    assert thorough_meta["profile"] == "thorough"
