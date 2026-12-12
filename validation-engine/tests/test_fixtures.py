import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.execution import DockerRunner
from app.inputs import ProblemSpec, TestStrategy as Strategy, generate_tests, parse_input
from app.main import create_app


FIXTURE_PATHS = sorted((Path(__file__).resolve().parents[1] / "fixtures").glob("*.json"))


def load_benchmark(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(params=FIXTURE_PATHS, ids=lambda path: path.stem)
def benchmark(request):
    return load_benchmark(request.param)


@pytest.fixture(scope="module")
def docker_runner():
    if os.getenv("CODEDNA_DOCKER_TESTS") != "1":
        pytest.skip("set CODEDNA_DOCKER_TESTS=1 to run the isolated C++ benchmarks")
    runner = DockerRunner()
    if not runner.available():
        pytest.skip("the Docker sandbox image or runtime is unavailable")
    return runner


def reference_oracle(problem_id, stdin):
    _, *data = map(int, stdin.split())
    if problem_id == "maximum-element":
        return str(max(data))
    if problem_id == "array-summation":
        return str(sum(data))
    if problem_id == "count-distinct":
        return str(len(set(data)))

    target, *values = data
    if problem_id == "binary-search":
        result = target in values
    else:
        assert problem_id == "two-sum"
        result = any(
            value + other == target
            for index, value in enumerate(values)
            for other in values[index + 1 :]
        )
    return "YES" if result else "NO"


def generated_cases(benchmark, spec):
    strategies = [Strategy.model_validate(item) for item in benchmark["strategies"]]
    cases, warnings = generate_tests(spec, strategies, seed=42, count=6)
    assert not warnings
    assert cases
    return cases


def test_fixture_inputs_and_expected_reference_outputs(benchmark):
    spec = ProblemSpec.model_validate(benchmark["problem"])
    assert spec.id == benchmark["id"]
    assert benchmark["samples"] and benchmark["counterexamples"]
    extra_failures = [
        case for mutant in benchmark.get("additional_mutants", []) for case in mutant["counterexamples"]
    ]
    for item in benchmark["samples"] + benchmark["counterexamples"] + extra_failures:
        parse_input(spec, item["stdin"])
        assert reference_oracle(spec.id, item["stdin"]) == item["expected_stdout"].strip()

    assert all(
        item["expected_stdout"].split() == item["candidate_stdout"].split()
        for item in benchmark["samples"]
    )
    assert all(
        item["expected_stdout"].split() != item["candidate_stdout"].split()
        for item in benchmark["counterexamples"] + extra_failures
    )
    for generated in generated_cases(benchmark, spec):
        parse_input(spec, generated.stdin)


def compile_fixture(runner, submission):
    artifact, result = runner.compile(submission["source"], timeout=20)
    assert result.status == "ok", result
    assert artifact is not None
    return artifact


def test_fixture_submissions_against_samples_and_generated_cases(benchmark, docker_runner):
    spec = ProblemSpec.model_validate(benchmark["problem"])
    artifacts = tuple(
        compile_fixture(docker_runner, submission)
        for submission in (benchmark["reference"], benchmark["candidate"])
    )
    known_cases = benchmark["samples"] + benchmark["counterexamples"][:1]
    for case in known_cases:
        reference, candidate = (
            docker_runner.run(artifact, case["stdin"], timeout=6) for artifact in artifacts
        )
        assert reference.status == candidate.status == "ok", (reference, candidate)
        assert reference.stdout.split() == case["expected_stdout"].split()
        assert candidate.stdout.split() == case["candidate_stdout"].split()

    generated = generated_cases(benchmark, spec)
    for case in generated:
        reference, candidate = (
            docker_runner.run(artifact, case.stdin, timeout=6) for artifact in artifacts
        )
        assert reference.status == candidate.status == "ok", (reference, candidate)
        assert reference.stdout.strip() == reference_oracle(spec.id, case.stdin)
        if reference.stdout.split() != candidate.stdout.split():
            break
    else:
        pytest.fail(f"automatic test generation missed the faulty {spec.id} submission")

    for mutant in benchmark.get("additional_mutants", []):
        candidate = compile_fixture(docker_runner, mutant["submission"])
        for case in mutant["counterexamples"]:
            result = docker_runner.run(candidate, case["stdin"], timeout=6)
            assert result.status == "ok", result
            assert result.stdout.split() == case["candidate_stdout"].split()
        for case in generated:
            result = docker_runner.run(candidate, case.stdin, timeout=6)
            assert result.status == "ok", result
            if result.stdout.strip() != reference_oracle(spec.id, case.stdin):
                break
        else:
            pytest.fail(f"automatic test generation missed the {mutant['category']} mutant")


def test_array_summation_performance_case():
    fixture = load_benchmark(next(path for path in FIXTURE_PATHS if path.stem == "array-summation"))
    example = fixture["performance_example"]
    stress_case = example["stress_case"]
    parse_input(ProblemSpec.model_validate(fixture["problem"]), stress_case["stdin"])
    _, *values = map(int, stress_case["stdin"].split())
    assert sum(map(abs, values)) == example["operation_count"]
    assert reference_oracle(fixture["id"], stress_case["stdin"]) == stress_case["expected_stdout"].strip()


def test_isolated_inefficient_sum_has_a_bounded_run(docker_runner):
    fixture = load_benchmark(next(path for path in FIXTURE_PATHS if path.stem == "array-summation"))
    example = fixture["performance_example"]
    artifact = compile_fixture(docker_runner, example["submission"])
    sample = fixture["samples"][0]
    result = docker_runner.run(artifact, sample["stdin"], timeout=6)
    assert result.status == "ok", result
    assert result.stdout.split() == sample["expected_stdout"].split()

    stress_case = example["stress_case"]
    result = docker_runner.run(artifact, stress_case["stdin"], timeout=example["wall_budget_seconds"])
    assert result.status in {"timeout", "ok"}, result
    if result.status == "ok":
        assert result.stdout.split() == stress_case["expected_stdout"].split()


def test_isolated_api_returns_a_smaller_verified_counterexample(docker_runner):
    fixture = load_benchmark(next(path for path in FIXTURE_PATHS if path.stem == "maximum-element"))
    payload = {
        **{key: fixture[key] for key in ("problem", "reference", "candidate")},
        "stdin": fixture["reduction_example"]["original"],
        "limits": {"wall_seconds": 120, "run_seconds": 6, "reduction_seconds": 45},
    }
    with TestClient(create_app(docker_runner)) as api:
        response = api.post("/v1/minimize-counterexample", json=payload)

    assert response.status_code == 200, response.text
    report = response.json()
    assert report["complete"] and report["verdict"] == "verified_failure"
    reduction = report["counterexample"]
    assert reduction["reduced_complexity"] < reduction["original_complexity"]
    assert reduction["reduced"]["outcome"] == "wrong_answer"
    assert reduction["reduced"]["candidate"]["stdout"].strip() == "0"
    assert reduction["reduced"]["reference"]["stdout"].strip() == reference_oracle(
        fixture["id"], reduction["reduced"]["case"]["stdin"]
    )
