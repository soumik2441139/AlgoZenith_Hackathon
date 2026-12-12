import pytest
from pydantic import ValidationError

from app.inputs import (
    ProblemSpec,
    TestStrategy as Strategy,
    complexity,
    generate_tests,
    make_case,
    parse_input,
    reductions,
)


def array_problem(**array_options):
    return ProblemSpec.model_validate({
        "id": "test-array",
        "fields": [
            {"kind": "int", "name": "n", "min": 0, "max": 8},
            {
                "kind": "array", "name": "values", "length_from": "n",
                "min": -8, "max": 8, **array_options,
            },
        ],
    })


def test_constraints_and_encoding():
    problem = array_problem(order="sorted", distinct=True)
    rows = [{"n": 3, "values": [-8, 0, 8]}]
    case = make_case(problem, rows, "example")
    assert case.stdin == "3\n-8 0 8\n"
    assert parse_input(problem, "3 -8 0 8\n") == rows
    assert parse_input(problem, "0\n") == [{"n": 0, "values": []}]
    for invalid in ("-1", "2 0", "2 0 0", "2 8 0", "2 0 9", "1\x1c0", "1 1 trailing"):
        with pytest.raises(ValueError):
            parse_input(problem, invalid)


def test_problem_spec_rejects_unsupported_relationships():
    with pytest.raises(ValidationError, match="earlier integer"):
        ProblemSpec.model_validate({
            "id": "bad",
            "fields": [{"kind": "array", "name": "a", "length_from": "n", "min": 0, "max": 3}],
        })
    with pytest.raises(ValidationError):
        ProblemSpec.model_validate({
            "id": "bad",
            "fields": [{"kind": "int", "name": "n", "min": 0, "max": "3"}],
        })


def test_counted_rows_and_empty_length_prefixed_strings():
    problem = ProblemSpec.model_validate({
        "id": "words", "counted": True, "min_cases": 1, "max_cases": 3,
        "fields": [
            {"kind": "int", "name": "n", "min": 0, "max": 4},
            {"kind": "string", "name": "word", "alphabet": "abc", "min_length": 0,
             "max_length": 4, "length_from": "n"},
            {"kind": "int", "name": "tail", "min": 1, "max": 3},
        ],
    })
    rows = [{"n": 0, "word": "", "tail": 1}, {"n": 2, "word": "ab", "tail": 3}]
    assert parse_input(problem, make_case(problem, rows, "fixture").stdin) == rows
    with pytest.raises(ValueError):
        parse_input(problem, "2\n0 1\n2 ax 3\n")
    with pytest.raises(ValueError):
        parse_input(problem, "4 0 1 0 1 0 1 0 1")


def test_generation_is_seeded_deduplicated_and_valid():
    problem = array_problem(order="sorted", distinct=True)
    strategies = [Strategy(id="unknown", priority=100), Strategy(id="random")]
    cases, warnings = generate_tests(problem, strategies, seed=87, count=20)
    assert (cases, warnings) == generate_tests(problem, strategies, seed=87, count=20)
    assert cases != generate_tests(problem, strategies, seed=88, count=20)[0]
    assert warnings and "unknown" in warnings[0]
    assert len(cases) == len({case.stdin for case in cases}) == 20
    for case in cases:
        assert parse_input(problem, case.stdin)


def test_distinct_generation_supports_full_signed_64_bit_domain():
    problem = array_problem(min=-(2**63), max=2**63 - 1, distinct=True)
    cases, warnings = generate_tests(problem, [Strategy(id="random")], seed=18, count=4)
    values = [row["values"] for case in cases for row in parse_input(problem, case.stdin)]
    assert not warnings
    assert len(values) == 4
    assert all(len(items) == len(set(items)) for items in values)


@pytest.mark.parametrize("strategy", ["all_negative", "min", "max", "alternating", "all_equal", "duplicates", "unsorted", "overflow"])
def test_targeted_strategies_emit_valid_cases(strategy):
    problem = array_problem()
    cases, warnings = generate_tests(problem, [Strategy(id=strategy)], seed=5, count=3)
    assert cases
    assert not warnings
    assert cases[0].strategy == strategy
    for case in cases:
        assert parse_input(problem, case.stdin)


def test_reductions_preserve_dependent_lengths_and_constraints():
    problem = array_problem(order="unsorted", distinct=True)
    rows = parse_input(problem, "5\n7 6 5 2 1\n")
    variants = list(reductions(problem, rows))
    assert variants
    assert any(variant[0]["n"] < 5 for variant in variants)
    for variant in variants:
        assert parse_input(problem, make_case(problem, variant, "reduction").stdin) == variant
        assert complexity(variant) < complexity(rows)
    assert list(reductions(problem, rows, stop=lambda: True)) == []


def test_targeted_cases_follow_compatible_targets_and_scalar_line_layout():
    specification = {
        "id": "targeted-array",
        "fields": [
            {"kind": "int", "name": "n", "min": 1, "max": 12},
            {"kind": "int", "name": "target", "min": -100, "max": 100},
            {"kind": "array", "name": "values", "length_from": "n", "min": -100, "max": 100},
        ],
    }
    expanded = ProblemSpec.model_validate(specification)
    grouped = ProblemSpec.model_validate({**specification, "group_initial_integers": True})
    cases, _ = generate_tests(grouped, [Strategy(id="unsorted")], seed=42, count=1)
    row = parse_input(grouped, cases[0].stdin)[0]
    assert row["values"][0] > row["values"][1]
    assert row["values"][1] + row["values"][2] == row["target"]
    assert cases[0].stdin.splitlines()[0] == f"{row['n']} {row['target']}"
    assert make_case(expanded, [row], "unsorted").stdin.splitlines()[:2] == [str(row["n"]), str(row["target"])]

    cases, _ = generate_tests(grouped, [Strategy(id="duplicates")], seed=42, count=1)
    row = parse_input(grouped, cases[0].stdin)[0]
    assert len(row["values"]) >= 3
    assert row["values"].count(row["target"]) >= 3
