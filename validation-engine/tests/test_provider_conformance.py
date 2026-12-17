"""Parameterized provider interface conformance, Daytona security, and budget settlement tests.

Prevents elementary provider integration regressions (missing `provider_name`,
incompatible `compile_and_run_batch` signatures, hardcoded `/health` fallbacks,
weak sandbox privilege isolation, or broken spend settlement) from reaching CI/staging.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.batch_protocol import BatchCaseInput, BatchExecutionOutcome
from app.engine import Engine
from app.execution import DockerRunner, build_sandbox_runner
from app.main import create_app
from app.modal_sandbox import DatabaseModalSpendGuard, ModalSandboxRunner, ModalSpendGuard
from app.models import MutationRequest, ValidationRequest
from app.providers.adapters.daytona.provider import (
    DaytonaExecutionProvider,
    DaytonaSandboxRunner,
    evaluate_daytona_budget_warning,
)


class _RecordingFakeDaytonaSandbox:
    def __init__(self, *, buggy_marker: str = "BUG") -> None:
        self.id = "sb-daytona-test-001"
        self.uploads: dict[str, bytes] = {}
        self.commands: list[str] = []
        self.deleted = False
        self._buggy_marker = buggy_marker
        self._is_buggy = False

        class _FS:
            def __init__(self, parent: "_RecordingFakeDaytonaSandbox") -> None:
                self._p = parent

            def upload_file(self, content: bytes, path: str) -> None:
                self._p.uploads[path] = content
                if path.endswith(".cpp"):
                    self._p._is_buggy = self._p._buggy_marker in content.decode("utf-8", errors="replace")

        class _Proc:
            def __init__(self, parent: "_RecordingFakeDaytonaSandbox") -> None:
                self._p = parent

            def exec(self, command: str, cwd: str | None = None, env: dict | None = None, timeout: int = 30) -> Any:
                assert env == {} or env is None, "Secrets must never be injected into sandbox exec env"
                self._p.commands.append(command)
                if "g++" in command:
                    return SimpleNamespace(exit_code=0, result="", stderr="")
                out = "wrong\n" if self._p._is_buggy else "42\n"
                return SimpleNamespace(exit_code=0, result=out, stderr="")

        self.fs = _FS(self)
        self.process = _Proc(self)

    def delete(self, timeout: float = 15.0) -> None:
        self.deleted = True


class _FakeDaytonaClient:
    def __init__(self) -> None:
        self.created_calls: list[dict[str, Any]] = []
        self.sandboxes: list[_RecordingFakeDaytonaSandbox] = []

        class _V2:
            def __init__(self, parent: "_FakeDaytonaClient") -> None:
                self._p = parent

            def create(self, image: str, **kwargs: Any) -> _RecordingFakeDaytonaSandbox:
                self._p.created_calls.append({"image": image, **kwargs})
                sb = _RecordingFakeDaytonaSandbox()
                self._p.sandboxes.append(sb)
                return sb

        self.v2 = _V2(self)

    def close(self) -> None:
        return None


@pytest.mark.parametrize(
    "runner_cls,expected_provider_name",
    [
        (DockerRunner, "docker"),
        (ModalSandboxRunner, "modal"),
        (DaytonaSandboxRunner, "daytona"),
    ],
)
def test_all_runners_conform_to_engine_contract(runner_cls: type, expected_provider_name: str) -> None:
    """Every runner must declare `provider_name` and match Engine's positional call contract."""
    assert getattr(runner_cls, "provider_name", None) == expected_provider_name

    for method_name in ("available", "identity", "compile", "run"):
        assert callable(getattr(runner_cls, method_name, None)), f"{runner_cls.__name__} missing {method_name}()"

    compile_sig = inspect.signature(runner_cls.compile)
    assert len([p for p in compile_sig.parameters.values() if p.name != "self"]) >= 2

    run_sig = inspect.signature(runner_cls.run)
    assert len([p for p in run_sig.parameters.values() if p.name != "self"]) >= 3

    batch_fn = getattr(runner_cls, "compile_and_run_batch", None)
    if callable(batch_fn):
        sig = inspect.signature(batch_fn)
        params = list(sig.parameters.values())[1:]  # skip self
        # Engine invokes: runner.compile_and_run_batch(source, cases, compile_seconds, run_seconds, workflow_deadline=...)
        assert len(params) >= 4
        for idx, pname in enumerate(("source", "cases", "compile_timeout", "run_timeout")):
            assert params[idx].name == pname, f"{runner_cls.__name__}.compile_and_run_batch arg {idx} must be {pname}"
            assert params[idx].kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            ), f"{runner_cls.__name__}.compile_and_run_batch({pname}) must accept positional arguments"
        assert "workflow_deadline" in sig.parameters


def test_build_sandbox_runner_selects_daytona_and_reports_health(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """FastAPI /health must report execution_provider='daytona' and sandbox_ready=True when configured."""
    monkeypatch.setenv("CODEDNA_EXECUTION_PROVIDER", "daytona")
    monkeypatch.setenv("DAYTONA_ENABLED", "true")
    monkeypatch.setenv("DAYTONA_API_KEY", "dtn_test_key_never_used_over_network")
    monkeypatch.setenv("DAYTONA_SERVER_URL", "https://app.daytona.io/api")
    monkeypatch.setenv("CODEDNA_DAYTONA_MAX_MONTHLY_USD", "20.00")
    monkeypatch.setenv("CODEDNA_DAYTONA_SPEND_LEDGER_PATH", str(tmp_path / "daytona_spend.json"))
    monkeypatch.delenv("CODEDNA_DAYTONA_SPEND_DATABASE_URL", raising=False)
    # Works identically in CI jobs that do not install optional cloud SDK packages
    monkeypatch.setattr(DaytonaExecutionProvider, "_has_transport", lambda self: True)

    runner = build_sandbox_runner("daytona")
    assert isinstance(runner, DaytonaSandboxRunner)
    assert runner.provider_name == "daytona"

    app = create_app()
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["execution_provider"] == "daytona"
    assert body["sandbox_ready"] is True


def test_daytona_engine_validate_mutation_security_and_settlement(tmp_path) -> None:
    """End-to-end Engine.validate + Engine.mutation through DaytonaSandboxRunner verifies security & settlement."""
    fake_client = _FakeDaytonaClient()
    guard = ModalSpendGuard(max_monthly_usd=20.0, state_path=tmp_path / "daytona_ledger.json")
    provider = DaytonaExecutionProvider(
        enabled=True,
        api_key="dtn_fake_key",
        server_url="https://app.daytona.io/api",
        client_factory=lambda: fake_client,
        spend_guard=guard,
    )
    runner = DaytonaSandboxRunner(provider=provider)
    engine = Engine(runner)

    problem = {"id": "p1", "fields": [{"name": "n", "kind": "int", "min": 1, "max": 10}]}
    vreq = ValidationRequest.model_validate(
        {
            "problem": problem,
            "reference": {"id": "ref", "source": "int main(){return 0;}"},
            "candidate": {"id": "cand", "source": "// BUG\nint main(){return 0;}"},
            "count": 3,
            "seed": 42,
            "limits": {
                "wall_seconds": 30,
                "compile_seconds": 15,
                "run_seconds": 4,
                "reduction_seconds": 0,
                "reduction_attempts": 0,
            },
        }
    )
    vrep = engine.validate(vreq)
    assert vrep.verdict == "verified_failure"
    assert vrep.counterexample is not None

    mreq = MutationRequest.model_validate(
        {
            "problem": problem,
            "reference": {"id": "ref", "source": "int main(){return 0;}"},
            "mutants": [{"id": "m1", "source": "// BUG\nint main(){return 0;}"}],
            "count": 3,
            "seed": 42,
            "limits": {
                "wall_seconds": 30,
                "compile_seconds": 15,
                "run_seconds": 4,
                "reduction_seconds": 0,
                "reduction_attempts": 0,
            },
        }
    )
    mrep = engine.mutation(mreq)
    assert len(mrep.mutants) == 1
    assert mrep.mutants[0].status == "detected"

    # Verify strict security invariants across every created sandbox
    assert len(fake_client.sandboxes) >= 4  # ref + cand (validate) + ref + mutant (mutation)
    for call in fake_client.created_calls:
        assert call["env"] == {}
        assert call["persistent"] is False
        assert call["network_policy"]["block_all"] is True

    for sb in fake_client.sandboxes:
        assert sb.deleted is True, "Every Daytona sandbox must be deleted in finally:"
        compile_cmds = [c for c in sb.commands if "g++" in c]
        run_cmds = [c for c in sb.commands if "g++" not in c]
        assert len(compile_cmds) == 1
        assert "/opt/codedna_bin/submission" in compile_cmds[0]
        assert "chown root:root /opt/codedna_bin/submission" in compile_cmds[0]
        assert "chmod 555 /opt/codedna_bin/submission" in compile_cmds[0]
        assert len(run_cmds) == 3
        for rcmd in run_cmds:
            assert "setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs" in rcmd
            assert "head -c 16385" in rcmd
            assert "timeout -s KILL" in rcmd
            assert "pkill -9 -u 65534" in rcmd
            assert "ulimit -u 64" in rcmd

    # Verify spend guard recorded invocations and settled cleanly below cap
    snap = guard.snapshot()
    assert snap["invocations"] == len(fake_client.sandboxes)
    assert 0.0 < snap["spent_usd"] < 20.0


def test_daytona_database_spend_guard_isolation_and_idempotent_settlement(tmp_path) -> None:
    """Daytona accounting must stay isolated from Modal and prevent duplicate settlement."""
    db_url = f"sqlite:///{(tmp_path / 'spend.db').as_posix()}"
    modal_guard = DatabaseModalSpendGuard(database_url=db_url, max_monthly_usd=0.50, provider="modal")
    daytona_guard = DatabaseModalSpendGuard(database_url=db_url, max_monthly_usd=20.00, provider="daytona")

    ok_m, _ = modal_guard.reserve(estimated_usd=0.45)
    assert ok_m is True
    ok_d, _ = daytona_guard.reserve(estimated_usd=1.00)
    assert ok_d is True

    # Modal stays isolated at 0.45; Daytona settles from 1.00 down to 0.05
    s1 = daytona_guard.settle(reserved_usd=1.00, actual_usd=0.05, execution_id="exec-uniq-1")
    assert s1["settled"] is True
    # Duplicate settlement for same execution_id must be ignored
    s2 = daytona_guard.settle(reserved_usd=1.00, actual_usd=0.05, execution_id="exec-uniq-1")
    assert s2["settled"] is False
    assert s2["reason"] == "duplicate_settlement_ignored"

    assert round(modal_guard.snapshot()["spent_usd"], 4) == 0.45
    assert round(daytona_guard.snapshot()["spent_usd"], 4) == 0.05

    # Threshold warnings 50 / 75 / 90 / 95 / 100%
    assert evaluate_daytona_budget_warning(10.0, 20.0)["warning_level"] == "notice_50pct"
    assert evaluate_daytona_budget_warning(15.0, 20.0)["warning_level"] == "elevated_75pct"
    assert evaluate_daytona_budget_warning(18.0, 20.0)["warning_level"] == "high_90pct"
    assert evaluate_daytona_budget_warning(19.0, 20.0)["warning_level"] == "critical_95pct"
    assert evaluate_daytona_budget_warning(20.0, 20.0)["warning_level"] == "cap_reached_100pct"
