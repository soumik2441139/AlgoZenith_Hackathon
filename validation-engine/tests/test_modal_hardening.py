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
