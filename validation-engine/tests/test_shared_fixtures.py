"""Audit the product-owned catalog without vendoring a second copy."""

from itertools import combinations
import json
import os
from pathlib import Path

import pytest

from app.engine import generate
from app.inputs import parse_input


CATALOG_IDS = (
    "max-element-negative",
    "array-sum-overflow",
    "two-sum-unsorted",
    "binary-search-boundary",
    "subarray-duplicates",
)
DEFAULT_CATALOG = Path(__file__).resolve().parents[2] / "fixtures" / "problems.json"


@pytest.fixture(scope="module")
def catalog():
    configured = os.getenv("CODEDNA_SHARED_FIXTURES")
    path = Path(configured) if configured is not None else DEFAULT_CATALOG
    if not path.is_file() and configured is None:
        pytest.skip("product catalog is outside this checkout; set CODEDNA_SHARED_FIXTURES")
    return {
        problem["problem_id"]: problem
        for problem in json.loads(path.read_text(encoding="utf-8"))
    }


@pytest.fixture(params=CATALOG_IDS)
def problem(request, catalog):
    return catalog[request.param]


def decode(problem, stdin):
    schema = problem["formal_schema"]
    n, *values = map(int, stdin.split())
    assert schema["n_min"] <= n <= schema["n_max"]
    target = values.pop(0) if schema["type"] != "int_array" else None
    if target is not None:
        if "target_min" in schema and "target_max" in schema:
            assert schema["target_min"] <= target <= schema["target_max"]
        elif problem["problem_id"] in {"two-sum-unsorted", "binary-search-boundary"}:
            # These catalog statements specify the bound only in prose.
            assert -10**9 <= target <= 10**9
    assert len(values) == n
    assert all(schema["val_min"] <= value <= schema["val_max"] for value in values)
    if schema["type"] == "sorted_int_array_with_target":
        assert values == sorted(values)
    return target, values


def reference_output(problem_id, target, values):
    if problem_id == "max-element-negative":
        return str(max(values))
    if problem_id == "array-sum-overflow":
        return str(sum(values))
    if problem_id == "two-sum-unsorted":
        return "YES" if any(left + right == target for left, right in combinations(values, 2)) else "NO"
    if problem_id == "binary-search-boundary":
        return str(values.index(target) if target in values else -1)
    assert problem_id == "subarray-duplicates"
    count = 0
    for left in range(len(values)):
        subtotal = 0
        for right in range(left, len(values)):
            subtotal += values[right]
            count += subtotal == target
    return str(count)


def flawed_output(problem_id, target, values):
    if problem_id == "max-element-negative":
        return str(max(0, max(values)))
    if problem_id == "array-sum-overflow":
        # Model the catalog's expected 32-bit wraparound, which its C++ source
        # does not guarantee because signed overflow is undefined.
        return str((sum(values) + 2**31) % 2**32 - 2**31)
    if problem_id == "two-sum-unsorted":
        left, right = 0, len(values) - 1
        while left < right:
            total = values[left] + values[right]
            if total == target:
                return "YES"
            if total < target:
                left += 1
            else:
                right -= 1
        return "NO"
    if problem_id == "binary-search-boundary":
        left, right = 0, len(values) - 1
        while left <= right:
            mid = left + (right - left) // 2
            if values[mid] == target:
                return str(mid)
            if values[mid] < target:
                left = mid + 1
            else:
                right = mid - 1
        return "-1"
    assert problem_id == "subarray-duplicates"
    seen = {0}
    total = count = 0
    for value in values:
        total += value
        count += total - target in seen
        seen.add(total)
    return str(count)


def test_catalog_reference_outputs_and_original_failures(problem):
    problem_id = problem["problem_id"]
    for sample in problem["sample_cases"]:
        target, values = decode(problem, sample["input"])
        assert reference_output(problem_id, target, values) == sample["output"]
        assert flawed_output(problem_id, target, values) == sample["output"]

    for example in problem["known_counterexamples"]:
        target, values = decode(problem, example["original_input"])
        assert reference_output(problem_id, target, values) != flawed_output(problem_id, target, values)
        target, values = decode(problem, example["reduced_input"])
        assert reference_output(problem_id, target, values) == example["expected_output"]


def test_catalog_reduced_failures(problem):
    problem_id = problem["problem_id"]
    for example in problem["known_counterexamples"]:
        target, values = decode(problem, example["reduced_input"])
        observed = flawed_output(problem_id, target, values)
        if problem_id == "binary-search-boundary" and target == 5 and values == [5, 5]:
            # The checked-in legacy pair returns index 0 for both programs.
            # Three repeated values are needed to place the first midpoint at 1.
            assert reference_output(problem_id, 5, [5, 5, 5]) == "0"
            assert flawed_output(problem_id, 5, [5, 5, 5]) == "1"
            pytest.xfail("product catalog's two-element reduction does not expose the candidate")
        assert observed == example["actual_output"] != example["expected_output"]


def test_catalog_adapter_keeps_problem_semantics_and_generates_reproducible_inputs(problem):
    from app.product_contract import ProductValidationRequest, to_validation_request

    product_request = ProductValidationRequest.model_validate({
        "problem_id": problem["problem_id"],
        "formal_schema": problem["formal_schema"],
        "constraints": problem["constraints"],
        "reference_solution": problem["reference_solution"],
        "candidate_solution": problem["flawed_candidate"],
        "strategies": problem["default_strategies"],
        "test_count": 8,
        "seed": 42,
    })
    request = to_validation_request(product_request)
    spec = request.problem
    assert spec.id == problem["problem_id"]
    assert request.reference.source == problem["reference_solution"]
    assert request.candidate.source == problem["flawed_candidate"]
    assert request.count == 8 and request.seed == 42
    suite = generate(request)
    assert suite.cases
    assert generate(request) == suite
    modeled_mismatches = 0
    for case in suite.cases:
        parse_input(spec, case.stdin)
        target, values = decode(problem, case.stdin)
        header = [str(len(values))]
        if target is not None:
            header.append(str(target))
        assert case.stdin.splitlines()[0].split() == header
        modeled_mismatches += (
            reference_output(spec.id, target, values) != flawed_output(spec.id, target, values)
        )
    assert modeled_mismatches
    for sample in problem["sample_cases"]:
        parse_input(spec, sample["input"])
    for example in problem["known_counterexamples"]:
        parse_input(spec, example["original_input"])
        parse_input(spec, example["reduced_input"])
