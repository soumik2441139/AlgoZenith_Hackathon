from pathlib import Path
import json

from app.engine import Engine, compare_tokens
from app.models import ExecutionResult, MutationRequest, ValidationRequest


class SimulatedRunner:
    """Deterministic stub for workflow tests. The Docker suite runs actual C++."""

    def available(self):
        return True

    def identity(self):
        return "simulated"

    def compile(self, source, timeout):
        if source == "invalid":
            return None, ExecutionResult(status="compile_error", stderr="simulated compiler error")
        return source.encode(), ExecutionResult(status="ok")

    def run(self, artifact, stdin, timeout):
        values = list(map(int, stdin.split()))[1:]
        if artifact == b"broken":
            return ExecutionResult(status="runtime_error")
        if artifact == b"unavailable":
            return ExecutionResult(status="infrastructure_error")
        result = max([0, *values]) if artifact == b"bug" else max(values)
        return ExecutionResult(status="ok", stdout=f"{result}\n")


def request_data():
    fixtures = Path(__file__).resolve().parents[1] / "fixtures"
    fixture = json.loads((fixtures / "maximum-element.json").read_text(encoding="utf-8"))
    return {
        "problem": fixture["problem"],
        "candidate": {"id": "wrong", "source": "bug"},
        "reference": {"id": "correct", "source": "truth"},
        "strategies": [{"id": "all_negative", "priority": 100}],
        "count": 4,
    }


def test_token_comparison():
    assert compare_tokens("1 \n 2\t", "1 2")
    assert not compare_tokens("1.0", "1")
    assert not compare_tokens("1\u00a02", "1 2")


def test_verified_failure_and_reduction():
    engine = Engine(SimulatedRunner())
    data = request_data()
    report = engine.validate(ValidationRequest.model_validate(data), stdin="3\n-9 -7 -4\n")
    assert report.verdict == "verified_failure"
    assert report.counterexample is not None
    reduction = report.counterexample
    assert reduction.reduced.outcome == reduction.original.outcome == "wrong_answer"
    assert reduction.reduced_complexity < reduction.original_complexity
    assert reduction.reduced.candidate.stdout == "0\n"


def test_reference_failure_is_inconclusive():
    data = request_data()
    data["reference"]["source"] = "broken"
    report = Engine(SimulatedRunner()).validate(ValidationRequest.model_validate(data))
    assert report.verdict == "inconclusive"
    assert not report.complete
    assert all(case.outcome == "reference_failure" for case in report.cases)
    assert report.counterexample is None


def test_reduction_budget_preserves_original():
    data = request_data()
    data["limits"] = {"reduction_attempts": 0}
    report = Engine(SimulatedRunner()).validate(
        ValidationRequest.model_validate(data), stdin="3\n-9 -7 -4\n"
    )
    reduction = report.counterexample
    assert reduction is not None
    assert reduction.stop_reason == "attempt_limit"
    assert not reduction.completed
    assert reduction.attempts == 0
    assert reduction.reduced == reduction.original


def test_reduction_rejects_different_failure_category():
    class DifferentFailure(SimulatedRunner):
        def run(self, artifact, stdin, timeout):
            if artifact == b"bug" and stdin.split()[0] == "1":
                return ExecutionResult(status="runtime_error")
            return super().run(artifact, stdin, timeout)

    report = Engine(DifferentFailure()).validate(
        ValidationRequest.model_validate(request_data()), stdin="3\n-9 -7 -4\n"
    )
    reduction = report.counterexample
    assert reduction is not None
    assert reduction.reduced.case.stdin.split()[0] == "2"
    assert reduction.reduced.outcome == "wrong_answer"


def test_candidate_infrastructure_failure_is_inconclusive():
    data = request_data()
    data["candidate"]["source"] = "unavailable"
    report = Engine(SimulatedRunner()).validate(ValidationRequest.model_validate(data))
    assert report.error.code == "sandbox_failure"
    assert report.verdict == "inconclusive"


def test_unknown_strategy_falls_back_with_warning():
    data = request_data()
    data["strategies"] = [{"id": "unknown"}]
    report = Engine(SimulatedRunner()).validate(ValidationRequest.model_validate(data))
    assert report.cases
    assert report.warnings[0].code == "unsupported_strategy"


def test_mutation_stats_exclude_uncompiled_and_indeterminate_submissions():
    data = request_data()
    faulty = data.pop("candidate")
    data["mutants"] = [
        faulty, {"id": "valid", "source": "truth"},
        {"id": "invalid", "source": "invalid"},
        {"id": "lost", "source": "unavailable"},
    ]
    report = Engine(SimulatedRunner()).mutation(MutationRequest.model_validate(data))
    assert (report.supplied, report.executable, report.detected, report.surviving,
            report.compile_invalid, report.inconclusive) == (4, 3, 1, 1, 1, 1)
    assert report.detection_rate == 0.5
    assert report.test_effectiveness == 1.0
    assert not report.complete
