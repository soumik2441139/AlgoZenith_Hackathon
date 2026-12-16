"""Regression tests for Modal Sandbox hardening (H5, H6, H7, M1)."""

from __future__ import annotations

import io
import time
from pathlib import Path

import pytest

from app.execution import START_MARKER, build_sandbox_runner
from app.modal_sandbox import (
    DatabaseModalSpendGuard,
    MODAL_CPU_HARD_TUPLE,
    ModalSandboxRunner,
    ModalSpendGuard,
    UnsupportedStreamError,
    _read_bounded_stream,
)

DIGEST_IMAGE = "ghcr.io/soumik2441139/codedna-sandbox@sha256:" + "a" * 64


class _CooperativeFakeSandbox:
    def __init__(
        self,
        *,
        stdout=b"",
        stderr=START_MARKER,
        returncode=0,
        wait_delay=0.0,
        terminate_delay=0.0,
        terminate_error: Exception | None = None,
        object_id="sb_test_1",
    ):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self._wait_delay = wait_delay
        self._terminate_delay = terminate_delay
        self._terminate_error = terminate_error
        self.object_id = object_id
        self.terminated = False

    def wait(self):
        if self._wait_delay:
            time.sleep(self._wait_delay)

    def terminate(self):
        if self._terminate_delay:
            time.sleep(self._terminate_delay)
        if self._terminate_error:
            raise self._terminate_error
        self.terminated = True


# ---------------------------------------------------------------------------
# H5: Shared transactional spending ledger (no stale overwrite / restart reset)
# ---------------------------------------------------------------------------


def test_h5_database_spend_guard_blocks_concurrent_overcommit_and_persists(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'modal_spend.db').as_posix()}"
    g1 = DatabaseModalSpendGuard(database_url=db_url, max_monthly_usd=1.0)
    g2 = DatabaseModalSpendGuard(database_url=db_url, max_monthly_usd=1.0)

    ok1, _ = g1.reserve(estimated_usd=0.75)
    ok2, reason2 = g2.reserve(estimated_usd=0.75)
    assert ok1 is True
    assert ok2 is False
    assert "ceiling reached" in reason2.lower()

    # Restarting a fresh guard against the same DB preserves the $0.75 spend
    g3 = DatabaseModalSpendGuard(database_url=db_url, max_monthly_usd=1.0)
    snap = g3.snapshot()
    assert snap["spent_usd"] == pytest.approx(0.75)
    assert snap["invocations"] == 1


def test_h5_file_spend_guard_reloads_under_lock_preventing_stale_overwrite(tmp_path: Path):
    ledger = tmp_path / "modal.json"
    g1 = ModalSpendGuard(max_monthly_usd=1.0, state_path=ledger)
    g2 = ModalSpendGuard(max_monthly_usd=1.0, state_path=ledger)

    ok1, _ = g1.reserve(estimated_usd=0.75)
    ok2, _ = g2.reserve(estimated_usd=0.75)
    assert ok1 is True
    assert ok2 is False
    assert g2.snapshot()["spent_usd"] == pytest.approx(0.75)


def test_h5_require_durable_fails_closed_without_storage():
    guard = ModalSpendGuard(max_monthly_usd=4.0, state_path=None, database_url=None, require_durable=True)
    ok, reason = guard.reserve(estimated_usd=0.01)
    assert ok is False
    assert "fail-closed" in reason.lower()


# ---------------------------------------------------------------------------
# H6: Hard (request, limit) CPU/memory tuples & pinned Modal SDK range
# ---------------------------------------------------------------------------


def test_h6_modal_passes_hard_resource_tuples_and_pins_sdk_range():
    captured_specs: list[dict] = []

    def _factory(**spec):
        captured_specs.append(spec)
        return _CooperativeFakeSandbox(stdout=b"\x7fELFcompiled", stderr=START_MARKER, returncode=0)

    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        require_digest=True,
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
        sandbox_factory=_factory,
    )
    art, res = runner.compile("int main(){}", timeout=5.0)
    assert res.status == "ok" and art is not None
    assert captured_specs[0]["cpu"] == MODAL_CPU_HARD_TUPLE == (1.0, 1.0)
    assert captured_specs[0]["memory_mib"] == (512, 512)
    assert captured_specs[0]["block_network"] is True
    assert captured_specs[0]["env"] == {}

    req_txt = (Path(__file__).resolve().parents[1] / "requirements-modal.txt").read_text(encoding="utf-8")
    assert "modal==1.7.0" in req_txt


def test_modal_image_command_overrides_docker_launcher_entrypoint(monkeypatch):
    import sys
    from types import SimpleNamespace

    captured: dict = {}

    class Image:
        def entrypoint(self, argv):
            captured["entrypoint"] = argv
            return self

    image = Image()

    def from_registry(ref):
        captured["image_ref"] = ref
        return image

    monkeypatch.setitem(sys.modules, "modal", SimpleNamespace(
        App=SimpleNamespace(lookup=lambda name, create_if_missing: "app"),
        Image=SimpleNamespace(from_registry=from_registry),
        Sandbox=SimpleNamespace(create=lambda *command, **kwargs: captured.update(command=command, kwargs=kwargs)),
    ))
    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        require_digest=True,
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
    )
    runner._create_modal_sandbox(operation="compile", memory_mib=512, timeout_seconds=10)
    assert captured["image_ref"] == DIGEST_IMAGE
    assert captured["entrypoint"] == ["/usr/bin/env"]
    assert captured["command"][:3] == ("/usr/bin/python3", "-I", "-c")
    assert captured["kwargs"]["image"] is image
    assert captured["kwargs"]["block_network"] is True
    assert captured["kwargs"]["env"] == {}


# ---------------------------------------------------------------------------
# H7: Single overall deadline across create/wait/read/terminate + persisted cleanup failure
# ---------------------------------------------------------------------------


def test_h7_stalled_create_and_stalled_wait_bound_by_deadline():
    def _stalled_create(**spec):
        time.sleep(2.0)
        return _CooperativeFakeSandbox()

    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        require_digest=True,
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
        sandbox_factory=_stalled_create,
    )
    t0 = time.monotonic()
    _, res = runner.compile("int main(){}", timeout=0.15)
    elapsed = time.monotonic() - t0
    assert res.status == "timeout"
    assert elapsed < 1.0

    # Stalled wait() + stalled terminate() persists cleanup failure without hanging
    db_guard = ModalSpendGuard(max_monthly_usd=5.0)
    stalled_sb = _CooperativeFakeSandbox(wait_delay=2.0, terminate_delay=2.0, object_id="sb_stuck_99")
    runner2 = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        require_digest=True,
        spend_guard=db_guard,
        sandbox_factory=lambda **spec: stalled_sb,
        cleanup_timeout_seconds=0.12,
    )
    t1 = time.monotonic()
    _, res2 = runner2.compile("int main(){}", timeout=0.15)
    elapsed2 = time.monotonic() - t1
    assert res2.status == "timeout"
    assert elapsed2 < 1.2
    assert runner2.cleanup_failures == 1
    assert runner2.pending_cleanup_records[0]["sandbox_id"] == "sb_stuck_99"


def test_modal_startup_has_separate_cap_without_extending_compile_or_workflow():
    def slow_create(**spec):
        time.sleep(0.06)
        return _CooperativeFakeSandbox(stdout=b"\x7fELFcompiled")

    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE, token_id="id", token_secret="secret",
        spend_guard=ModalSpendGuard(max_monthly_usd=5),
        sandbox_factory=slow_create, startup_timeout_seconds=0.12,
    )
    started = time.monotonic()
    binary, result = runner.compile("int main(){}", timeout=0.05,
                                    workflow_deadline=started + 0.2)
    assert result.status == "ok" and binary is not None
    assert 0.05 < time.monotonic() - started < 0.2

    runner._sandbox_factory = lambda **spec: _CooperativeFakeSandbox(
        stdout=b"\x7fELFcompiled", wait_delay=0.15)
    _, result = runner.compile("int main(){}", timeout=0.05,
                               workflow_deadline=time.monotonic() + 0.2)
    assert result.status == "timeout"  # Startup allowance cannot extend compilation.
    assert "wait" in result.stderr

    runner._sandbox_factory = slow_create
    started = time.monotonic()
    _, result = runner.compile("int main(){}", timeout=0.05,
                               workflow_deadline=started + 0.02)
    assert result.status == "timeout"  # Workflow deadline caps even the startup phase.
    assert time.monotonic() - started < 0.15


def test_production_modal_runner_enables_bounded_startup_allowance():
    runner = build_sandbox_runner("modal")
    assert runner.startup_timeout_seconds == 45.0


def test_modal_run_startup_is_separate_from_program_time():
    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE, token_id="id", token_secret="secret",
        spend_guard=ModalSpendGuard(max_monthly_usd=5),
        sandbox_factory=lambda **spec: (time.sleep(0.06) or _CooperativeFakeSandbox(stdout=b"ok")),
        startup_timeout_seconds=0.12,
    )
    result = runner.run(b"\x7fELFcompiled", "", timeout=0.05,
                        workflow_deadline=time.monotonic() + 0.2)
    assert result.status == "ok"
    assert result.stdout == "ok"


def test_h7_late_created_sandbox_is_terminated_after_host_timeout():
    import threading
    cleaned = threading.Event()

    class LateSandbox:
        object_id = "sb-late"

        def terminate(self):
            cleaned.set()

    def create(**kwargs):
        time.sleep(0.08)
        return LateSandbox()

    runner = ModalSandboxRunner(image_ref=DIGEST_IMAGE, token_id="id", token_secret="secret",
        spend_guard=ModalSpendGuard(max_monthly_usd=5), sandbox_factory=create)
    _, result = runner.compile("int main(){}", timeout=0.01)
    assert result.status == "timeout"
    assert cleaned.wait(0.5), "Late SDK creation must not lose its cleanup handle"


# ---------------------------------------------------------------------------
# M1: Reject streams that do not support bounded read(n) (no unbounded read() fallback)
# ---------------------------------------------------------------------------


class _UnboundedOnlyStream:
    def read(self):  # Intentionally rejects size argument
        return b"A" * 100_000


def test_m1_sdk_iterator_with_unbounded_read_uses_safe_iteration():
    class SDKStream:
        def read(self):
            raise AssertionError("Never use the SDK's whole-stream read")

        def __iter__(self):
            yield b"abcd"
            yield b"efgh"

    assert _read_bounded_stream(SDKStream(), limit=5) == (b"abcde", True)


def test_sdk_text_wire_preserves_non_utf8_elf(monkeypatch):
    import base64
    artifact = b'\x7fELF\xff\x00\xfe'

    class TextStream:
        def __init__(self, value): self.value = value
        def read(self): raise AssertionError('Never whole-stream read')
        def __iter__(self): yield base64.b64encode(self.value).decode('ascii')

    sandbox = _CooperativeFakeSandbox(stdout=TextStream(artifact),
        stderr=TextStream(START_MARKER), returncode=0)
    runner = ModalSandboxRunner(image_ref=DIGEST_IMAGE, token_id='id', token_secret='test',
        spend_guard=ModalSpendGuard(max_monthly_usd=5))
    monkeypatch.setattr(runner, '_sdk_installed', lambda: True)
    monkeypatch.setattr(runner, '_create_modal_sandbox', lambda **kwargs: sandbox)
    binary, result = runner.compile('int main(){}', timeout=5)
    assert result.status == 'ok', result
    assert binary == artifact


def test_ascii_wrapper_roundtrips_binary_and_bounds_flood(tmp_path):
    import base64
    import subprocess
    import sys
    from app.modal_wire import WIRE_WRAPPER
    launcher = tmp_path / 'trusted_fixture_launcher.py'
    launcher.write_text("import sys\nsys.stderr.buffer.write(b'CodeDNA sandbox child started\\n')\n"
        "sys.stdout.buffer.write(b'\\x7fELF\\xff\\x00')\n")
    result = subprocess.run([sys.executable, '-I', '-c', WIRE_WRAPPER, 'compile', str(launcher)],
        input=b'', capture_output=True, timeout=5)
    assert result.returncode == 0
    assert base64.b64decode(result.stdout, validate=True) == b'\x7fELF\xff\x00'
    assert base64.b64decode(result.stderr, validate=True) == START_MARKER
    launcher.write_text("import sys\nsys.stdout.buffer.write(b'x' * (3 * 1024 * 1024))\n")
    result = subprocess.run([sys.executable, '-I', '-c', WIRE_WRAPPER, 'run', str(launcher)],
        input=b'', capture_output=True, timeout=5)
    assert result.returncode == 2
    assert len(base64.b64decode(result.stdout, validate=True)) <= 16 * 1024 + 1


def test_ascii_wrapper_stops_flooding_descendants(tmp_path):
    import os
    import subprocess
    import sys
    if os.name == 'nt':
        # POSIX process-group behavior is exercised by real Linux CI, without a skip.
        return
    from app.modal_wire import WIRE_WRAPPER
    launcher = tmp_path / 'trusted_descendant_fixture.py'
    launcher.write_text("import subprocess,sys,time\n"
        "subprocess.Popen([sys.executable,'-c',\"import sys; sys.stdout.buffer.write(b'x'*3000000)\"])\n"
        "time.sleep(30)\n")
    result = subprocess.run([sys.executable, '-I', '-c', WIRE_WRAPPER, 'run', str(launcher)],
        input=b'', capture_output=True, timeout=5)
    assert result.returncode == 2


def test_m1_bounded_stream_rejects_zero_arg_read_fail_closed():
    with pytest.raises(UnsupportedStreamError):
        _read_bounded_stream(_UnboundedOnlyStream(), limit=16)

    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        require_digest=True,
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
        sandbox_factory=lambda **spec: _CooperativeFakeSandbox(
            stdout=_UnboundedOnlyStream(), stderr=io.BytesIO(START_MARKER), returncode=0
        ),
    )
    _, res = runner.compile("int main(){}", timeout=5.0)
    assert res.status == "infrastructure_error"
    assert "stream safety violation" in res.stderr.lower()


# ---------------------------------------------------------------------------
# Remote-I/O deadline separation & internal WIRE_WRAPPER timeout enforcement
# ---------------------------------------------------------------------------


def test_modal_remote_io_overhead_allows_fast_program_over_slow_rpc():
    """Remote gRPC wait overhead does not falsely time out a fast C++ program."""
    sb = _CooperativeFakeSandbox(stdout=b"-1\n", stderr=START_MARKER, returncode=0, wait_delay=0.22)
    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        require_digest=True,
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
        sandbox_factory=lambda **spec: sb,
        remote_io_overhead_seconds=0.60,
    )
    res = runner.run(b"\x7fELF", "1\n-1\n", timeout=0.10)
    assert res.status == "ok", res
    assert res.stdout == "-1\n"
    assert sb.terminated is True
    assert runner.last_phase_timings["wait_s"] >= 0.20


def test_wire_wrapper_enforces_internal_exec_timeout_independently(tmp_path):
    """WIRE_WRAPPER kills a genuinely slow/infinite-loop child at exec_timeout (exit 124)
    even when io_timeout and host-side deadlines are much larger."""
    import base64
    import subprocess
    import sys
    from app.modal_wire import WIRE_WRAPPER

    launcher = tmp_path / "slow_launcher.py"
    launcher.write_text(
        "import sys, time\n"
        "sys.stderr.buffer.write(b'CodeDNA sandbox child started\\n')\n"
        "sys.stderr.buffer.flush()\n"
        "time.sleep(5.0)\n",
        encoding="utf-8",
    )
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-I", "-c", WIRE_WRAPPER, "run", str(launcher), "0.35", "5.0"],
        input=b"",
        capture_output=True,
        timeout=5.0,
    )
    elapsed = time.monotonic() - t0
    assert proc.returncode == 124
    assert elapsed < 2.0
    assert base64.b64decode(proc.stderr, validate=True).startswith(START_MARKER)


def test_modal_remote_io_overhead_cannot_bypass_workflow_deadline():
    """Overall workflow_deadline remains strictly authoritative over remote_io_overhead_seconds."""
    sb = _CooperativeFakeSandbox(stdout=b"0\n", stderr=START_MARKER, returncode=0, wait_delay=1.5)
    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        require_digest=True,
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
        sandbox_factory=lambda **spec: sb,
        remote_io_overhead_seconds=12.0,
        cleanup_timeout_seconds=0.2,
    )
    t0 = time.monotonic()
    res = runner.run(b"\x7fELF", "1\n1\n", timeout=4.0, workflow_deadline=t0 + 0.18)
    elapsed = time.monotonic() - t0
    assert res.status == "timeout"
    assert elapsed < 1.0
    assert sb.terminated is True


def test_modal_spend_reservation_includes_remote_io_overhead():
    """Conservative spending reservation accounts for bounded remote_io_overhead_seconds."""
    g_zero = ModalSpendGuard(max_monthly_usd=5.0)
    g_io = ModalSpendGuard(max_monthly_usd=5.0)
    r_zero = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        spend_guard=g_zero,
        sandbox_factory=lambda **spec: _CooperativeFakeSandbox(stdout=b"1\n", stderr=START_MARKER, returncode=0),
        startup_timeout_seconds=45.0,
        remote_io_overhead_seconds=0.0,
    )
    r_io = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        spend_guard=g_io,
        sandbox_factory=lambda **spec: _CooperativeFakeSandbox(stdout=b"1\n", stderr=START_MARKER, returncode=0),
        startup_timeout_seconds=45.0,
        remote_io_overhead_seconds=12.0,
    )
    assert r_zero.run(b"\x7fELF", "1\n", timeout=4.0).status == "ok"
    assert r_io.run(b"\x7fELF", "1\n", timeout=4.0).status == "ok"
    assert g_io.snapshot()["spent_usd"] > g_zero.snapshot()["spent_usd"]
    # Exact ratio check: (4 + 45 + 12) / (4 + 45) = 61 / 49
    assert g_io.snapshot()["spent_usd"] == pytest.approx(g_zero.snapshot()["spent_usd"] * (61.0 / 49.0), rel=1e-4)


def test_build_sandbox_runner_modal_sets_both_startup_and_io_overhead(monkeypatch):
    from app.execution import build_sandbox_runner
    from app.modal_sandbox import MODAL_REMOTE_IO_OVERHEAD_SECONDS, MODAL_STARTUP_DEADLINE_SECONDS

    monkeypatch.setenv("CODEDNA_EXECUTION_PROVIDER", "modal")
    runner = build_sandbox_runner()
    assert isinstance(runner, ModalSandboxRunner)
    assert runner.startup_timeout_seconds == MODAL_STARTUP_DEADLINE_SECONDS == 45.0
    assert runner.remote_io_overhead_seconds == MODAL_REMOTE_IO_OVERHEAD_SECONDS == 12.0


def test_wire_batch_wrapper_isolates_timeout_and_runtime_error_per_case(tmp_path):
    """WIRE_BATCH_WRAPPER runs each test case in its own subprocess so TLE/crash never poisons later cases."""
    import base64
    import io
    import json
    import struct
    import subprocess
    import sys
    from app.modal_wire import WIRE_BATCH_WRAPPER

    fake_launcher = tmp_path / "fake_batch_launcher.py"
    fake_launcher.write_text(
        "import struct, sys, time\n"
        "data = sys.stdin.buffer.read()\n"
        "art_len = struct.unpack('!I', data[:4])[0]\n"
        "inp = data[4 + art_len:].decode('utf-8')\n"
        "sys.stderr.buffer.write(b'CodeDNA sandbox child started\\n')\n"
        "sys.stderr.buffer.flush()\n"
        "if inp == 'slow':\n"
        "    while True:\n"
        "        time.sleep(0.05)\n"
        "elif inp == 'crash':\n"
        "    sys.exit(11)\n"
        "elif inp == 'flood':\n"
        "    sys.stdout.buffer.write(b'A' * 30000)\n"
        "    sys.stdout.buffer.flush()\n"
        "else:\n"
        "    sys.stdout.buffer.write(('echo:' + inp).encode('utf-8'))\n"
        "    sys.stdout.buffer.flush()\n",
        encoding="utf-8",
    )

    artifact = b"\x7fELF"
    cases = [b"fast1", b"slow", b"crash", b"flood", b"fast2"]
    payload = struct.pack("!I", len(artifact)) + artifact + struct.pack("!I", len(cases))
    for c in cases:
        payload += struct.pack("!I", len(c)) + c

    proc = subprocess.run(
        [sys.executable, "-I", "-c", WIRE_BATCH_WRAPPER, str(fake_launcher), "0.35", "5.0", "10.0"],
        input=payload,
        capture_output=True,
        timeout=10.0,
        check=False,
    )
    assert proc.returncode == 0
    assert base64.b64decode(proc.stderr, validate=True).startswith(START_MARKER)
    items = json.loads(base64.b64decode(proc.stdout, validate=True).decode("utf-8"))
    assert len(items) == 5

    # Decode via ModalSandboxRunner._decode_batch_item to verify full host-side contract
    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE, token_id="tok", token_secret="sec", spend_guard=ModalSpendGuard(max_monthly_usd=5.0)
    )
    decoded = [runner._decode_batch_item(item) for item in items]
    assert decoded[0].status == "ok" and decoded[0].stdout == "echo:fast1"
    assert decoded[1].status == "timeout"
    assert decoded[2].status == "runtime_error" and decoded[2].exit_code == 11
    assert decoded[3].status == "output_limit"
    assert decoded[4].status == "ok" and decoded[4].stdout == "echo:fast2"


def test_modal_run_batch_enforces_security_budget_and_cleanup():
    """run_batch uses 1 ephemeral sandbox with block_network=True, env={}, spend reservation, and cleanup."""
    import base64
    import io
    import json

    specs: list[dict] = []
    sandboxes: list[_CooperativeFakeSandbox] = []

    def factory(**spec):
        specs.append(spec)
        items = [
            {
                "stdout": base64.b64encode(b"10\n").decode("ascii"),
                "stderr": base64.b64encode(START_MARKER).decode("ascii"),
                "returncode": 0,
                "timed_out": False,
                "overflow": False,
                "duration_ms": 5,
            },
            {
                "stdout": base64.b64encode(b"-5\n").decode("ascii"),
                "stderr": base64.b64encode(START_MARKER).decode("ascii"),
                "returncode": 0,
                "timed_out": False,
                "overflow": False,
                "duration_ms": 4,
            },
        ]
        sb = _CooperativeFakeSandbox(
            stdout=json.dumps(items).encode("utf-8"),
            stderr=START_MARKER,
            returncode=0,
        )
        sandboxes.append(sb)
        return sb

    guard = ModalSpendGuard(max_monthly_usd=5.0)
    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        require_digest=True,
        spend_guard=guard,
        sandbox_factory=factory,
        startup_timeout_seconds=45.0,
        remote_io_overhead_seconds=12.0,
    )
    results = runner.run_batch(b"\x7fELF", ["1\n10\n", "1\n-5\n"], timeout=4.0)
    assert len(results) == 2
    assert [r.status for r in results] == ["ok", "ok"]
    assert [r.stdout for r in results] == ["10\n", "-5\n"]
    assert len(specs) == 1
    assert specs[0]["operation"] == "run_batch"
    assert specs[0]["block_network"] is True
    assert specs[0]["env"] == {}
    assert specs[0]["cpu"] == (1.0, 1.0)
    assert specs[0]["memory_mib"] == (128, 128)
    assert sandboxes[0].terminated is True
    assert runner.invocation_count == 1
    assert guard.snapshot()["invocations"] == 1
    assert guard.snapshot()["spent_usd"] > 0


def test_modal_run_batch_respects_workflow_deadline_and_terminates():
    """Workflow deadline stops a stalled batch sandbox and guarantees termination."""
    sb = _CooperativeFakeSandbox(stdout=b"[]", stderr=START_MARKER, returncode=0, wait_delay=1.5)
    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
        sandbox_factory=lambda **spec: sb,
        remote_io_overhead_seconds=12.0,
        cleanup_timeout_seconds=0.2,
    )
    t0 = time.monotonic()
    results = runner.run_batch(b"\x7fELF", ["1\n1\n", "1\n2\n"], timeout=4.0, workflow_deadline=t0 + 0.18)
    elapsed = time.monotonic() - t0
    assert len(results) == 2
    assert all(r.status == "timeout" for r in results)
    assert elapsed < 1.0
    assert sb.terminated is True


def test_engine_validate_parallel_compile_and_isolated_batches():
    """Engine.validate with ModalSandboxRunner runs ref+cand compiles in parallel and 1 batch sandbox per binary (4 total)."""
    import base64
    import io
    import json
    import struct
    from pathlib import Path
    from app.engine import Engine
    from app.models import ValidationRequest

    class _BatchCapableFakeSandbox:
        def __init__(self, operation: str, delay: float = 0.0) -> None:
            self.operation = operation
            self.delay = delay
            self.payload = bytearray()
            self.terminated = False
            self.returncode = 0
            self.stdout = None
            self.stderr = None
            self.stdin = self

        def write(self, data: bytes) -> None:
            self.payload.extend(data)

        def write_eof(self) -> None:
            pass

        def drain(self) -> None:
            pass

        def wait(self) -> None:
            if self.delay > 0:
                time.sleep(self.delay)
            raw = bytes(self.payload)
            if self.operation == "compile":
                src = raw.decode("utf-8")
                tag = b"REF" if "REF_IMPL" in src else b"CND"
                self.stdout = io.BytesIO(b"\x7fELF" + tag)
                self.stderr = io.BytesIO(START_MARKER)
            elif self.operation == "run_batch":
                art_len = struct.unpack("!I", raw[:4])[0]
                art = raw[4 : 4 + art_len]
                is_ref = art.endswith(b"REF")
                pos = 4 + art_len
                count = struct.unpack("!I", raw[pos : pos + 4])[0]
                pos += 4
                items = []
                for _ in range(count):
                    ilen = struct.unpack("!I", raw[pos : pos + 4])[0]
                    pos += 4
                    inp = raw[pos : pos + ilen].decode("utf-8")
                    pos += ilen
                    nums = [int(tok) for tok in inp.split()[1:]]
                    ans = max(nums) if is_ref else max([0] + nums)
                    items.append(
                        {
                            "stdout": base64.b64encode(f"{ans}\n".encode("utf-8")).decode("ascii"),
                            "stderr": base64.b64encode(START_MARKER).decode("ascii"),
                            "returncode": 0,
                            "timed_out": False,
                            "overflow": False,
                            "duration_ms": 2,
                        }
                    )
                self.stdout = io.BytesIO(json.dumps(items).encode("utf-8"))
                self.stderr = io.BytesIO(START_MARKER)
            else:
                art_len = struct.unpack("!I", raw[:4])[0]
                art = raw[4 : 4 + art_len]
                inp = raw[4 + art_len :].decode("utf-8")
                nums = [int(tok) for tok in inp.split()[1:]]
                ans = max(nums) if art.endswith(b"REF") else max([0] + nums)
                self.stdout = io.BytesIO(f"{ans}\n".encode("utf-8"))
                self.stderr = io.BytesIO(START_MARKER)

        def terminate(self) -> None:
            self.terminated = True

    created_ops: list[str] = []
    created_sandboxes: list[_BatchCapableFakeSandbox] = []

    def factory(**spec):
        op = spec["operation"]
        created_ops.append(op)
        # Simulate 0.25s cold compile per sandbox; parallel compile should take ~0.25s not ~0.50s
        sb = _BatchCapableFakeSandbox(op, delay=0.25 if op == "compile" else 0.02)
        created_sandboxes.append(sb)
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
    fixture = json.loads(
        (Path(__file__).resolve().parents[1] / "fixtures" / "maximum-element.json").read_text(encoding="utf-8")
    )
    req = ValidationRequest.model_validate(
        {
            "problem": fixture["problem"],
            "reference": {"id": "ref", "source": "// REF_IMPL"},
            "candidate": {"id": "cand", "source": "// CAND_IMPL"},
            "strategies": [{"id": "all_negative", "priority": 100}, {"id": "random", "priority": 50}],
            "count": 5,
            "seed": 42,
            "limits": {
                "wall_seconds": 30,
                "compile_seconds": 10,
                "run_seconds": 4,
                "reduction_seconds": 1,
                "reduction_attempts": 0,
            },
        }
    )
    t0 = time.monotonic()
    report = Engine(runner).validate(req)
    elapsed = time.monotonic() - t0

    assert report.complete is True
    assert report.verdict == "verified_failure"
    assert len(report.cases) == 5
    # Exactly 4 sandboxes: 2 parallel compiles + 1 ref run_batch + 1 cand run_batch (NOT 12!)
    assert created_ops.count("compile") == 2
    assert created_ops.count("run_batch") == 2
    assert len(created_ops) == 4
    # Reference and Candidate never shared a sandbox: each batch sandbox received a distinct artifact
    batch_payloads = [bytes(sb.payload) for sb in created_sandboxes if sb.operation == "run_batch"]
    assert len(batch_payloads) == 2
    assert any(b"\x7fELFREF" in p for p in batch_payloads)
    assert any(b"\x7fELFCND" in p for p in batch_payloads)
    assert all(sb.terminated for sb in created_sandboxes)
    # Parallel compilation proof: 2 x 0.25s compiles overlapped (< 0.45s total)
    assert elapsed < 0.48


def test_engine_mutation_uses_batch_sandboxes_per_binary():
    """Engine.mutation with ModalSandboxRunner uses 4 sandboxes for 1 mutant x 5 cases (not 12)."""
    import base64
    import io
    import json
    import struct
    from pathlib import Path
    from app.engine import Engine
    from app.models import MutationRequest

    class _MutationFakeSandbox:
        def __init__(self, operation: str) -> None:
            self.operation = operation
            self.payload = bytearray()
            self.terminated = False
            self.returncode = 0
            self.stdout = None
            self.stderr = None
            self.stdin = self

        def write(self, data: bytes) -> None:
            self.payload.extend(data)

        def write_eof(self) -> None:
            pass

        def drain(self) -> None:
            pass

        def wait(self) -> None:
            raw = bytes(self.payload)
            if self.operation == "compile":
                tag = b"REF" if b"REF_IMPL" in raw else b"MUT"
                self.stdout = io.BytesIO(b"\x7fELF" + tag)
                self.stderr = io.BytesIO(START_MARKER)
            else:
                art_len = struct.unpack("!I", raw[:4])[0]
                art = raw[4 : 4 + art_len]
                is_ref = art.endswith(b"REF")
                pos = 4 + art_len
                count = struct.unpack("!I", raw[pos : pos + 4])[0]
                pos += 4
                items = []
                for _ in range(count):
                    ilen = struct.unpack("!I", raw[pos : pos + 4])[0]
                    pos += 4
                    inp = raw[pos : pos + ilen].decode("utf-8")
                    pos += ilen
                    nums = [int(tok) for tok in inp.split()[1:]]
                    ans = max(nums) if is_ref else max([0] + nums)
                    items.append(
                        {
                            "stdout": base64.b64encode(f"{ans}\n".encode("utf-8")).decode("ascii"),
                            "stderr": base64.b64encode(START_MARKER).decode("ascii"),
                            "returncode": 0,
                            "timed_out": False,
                            "overflow": False,
                            "duration_ms": 1,
                        }
                    )
                self.stdout = io.BytesIO(json.dumps(items).encode("utf-8"))
                self.stderr = io.BytesIO(START_MARKER)

        def terminate(self) -> None:
            self.terminated = True

    ops: list[str] = []
    runner = ModalSandboxRunner(
        image_ref=DIGEST_IMAGE,
        token_id="tok",
        token_secret="sec",
        spend_guard=ModalSpendGuard(max_monthly_usd=5.0),
        sandbox_factory=lambda **spec: (ops.append(spec["operation"]) or _MutationFakeSandbox(spec["operation"])),
        startup_timeout_seconds=45.0,
        remote_io_overhead_seconds=12.0,
    )
    fixture = json.loads(
        (Path(__file__).resolve().parents[1] / "fixtures" / "maximum-element.json").read_text(encoding="utf-8")
    )
    req = MutationRequest.model_validate(
        {
            "problem": fixture["problem"],
            "reference": {"id": "ref", "source": "// REF_IMPL"},
            "mutants": [{"id": "m1", "source": "// MUT_IMPL"}],
            "strategies": [{"id": "all_negative", "priority": 100}, {"id": "random", "priority": 50}],
            "count": 5,
            "seed": 42,
            "limits": {"wall_seconds": 30, "compile_seconds": 10, "run_seconds": 4},
        }
    )
    report = Engine(runner).mutation(req)
    assert report.complete is True
    assert report.detected == 1
    assert report.detection_rate == 1.0
    assert ops == ["compile", "run_batch", "compile", "run_batch"]

