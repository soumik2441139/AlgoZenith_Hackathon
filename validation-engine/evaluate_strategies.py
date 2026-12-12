"""Compare four ordered test suites using the configured Docker sandbox."""

import argparse
from itertools import islice
import json
from pathlib import Path
from time import monotonic

from app.engine import Engine, VERIFIED, compare_tokens, generate
from app.execution import DockerRunner
from app.inputs import make_case, parse_input
from app.models import Limits, Submission
from app.product_contract import ProductValidationRequest, to_validation_request


def milliseconds(since):
    return round((monotonic() - since) * 1000, 2)


def validation_request(problem, candidate, strategies, seed, count):
    product = ProductValidationRequest(
        problem_id=problem["problem_id"], formal_schema=problem["formal_schema"],
        reference_solution=problem["reference_solution"], candidate_solution=candidate,
        strategies=strategies, seed=seed, test_count=count,
    )
    limits = Limits(wall_seconds=90, compile_seconds=15, run_seconds=4, reduction_seconds=30)
    return to_validation_request(product).model_copy(update={"limits": limits})


def outcome(expected, observed):
    if expected.status != "ok" or observed.status == "infrastructure_error":
        return "inconclusive"
    if observed.status != "ok":
        return observed.status
    return "match" if compare_tokens(expected.stdout, observed.stdout) else "wrong_answer"


def run_mutant(engine, request, artifact, compilation, cases, references):
    if artifact is None:
        return {
            "disposition": "compile_invalid" if compilation.status == "compile_error" else "inconclusive",
            "compile": compilation.model_dump(mode="json"),
            "cases": [],
        }
    results = []
    first = None
    execution_ms = 0.0
    for index, (case, expected) in enumerate(zip(cases, references), 1):
        started = monotonic()
        observed = engine.runner.run(artifact, case.stdin, request.limits.run_seconds) if expected.status == "ok" else None
        execution_ms += milliseconds(started)
        verdict = outcome(expected, observed) if observed else "inconclusive"
        record = {"test_id": case.id, "verdict": verdict,
                  "execution": observed.model_dump(mode="json") if observed else None}
        results.append(record)
        if first is None and verdict in VERIFIED:
            first = {**record, "test_index": index, "candidate_elapsed_ms": round(execution_ms, 2)}
    disposition = "inconclusive"
    if first:
        disposition = "detected"
    elif results and all(row["verdict"] == "match" for row in results):
        disposition = "survived"
    reduction = None
    if first:
        case = cases[first["test_index"] - 1]
        replay = engine.validate(request, stdin=case.stdin)
        reduction = replay.model_dump(mode="json") if (
            replay.cases and replay.cases[0].outcome == first["verdict"]
        ) else {"did_not_reproduce": True, "replay": replay.model_dump(mode="json")}
    return {"disposition": disposition, "compile": compilation.model_dump(mode="json"), "cases": results,
            "candidate_execution_ms": round(execution_ms, 2), "first_failure": first, "reduction": reduction}


def evaluate_problem(engine, problem, recommended, seed, count):
    common = validation_request(problem, problem["flawed_candidate"], problem["default_strategies"], seed, count)
    sample_cases = {}
    for sample in problem["sample_cases"]:
        rows = parse_input(common.problem, sample["input"])
        case = make_case(common.problem, rows, "ordinary_sample")
        sample_cases.setdefault(case.id, case)
    budget = min(count, len(sample_cases))
    if budget == 0:
        raise ValueError(f'{problem["problem_id"]} has no ordinary samples for a matched-count comparison')
    reference, reference_compile = engine.runner.compile(common.reference.source, common.limits.compile_seconds)
    mutants = {}
    for item in problem["extra_mutants"]:
        submission = Submission(id=item["mutant_id"], source=item["source_code"])
        if reference is not None:
            mutants[submission.id] = (submission, *engine.runner.compile(submission.source, common.limits.compile_seconds))
    result = {"problem_id": problem["problem_id"], "seed": seed, "case_budget": budget,
              "reference_compile": reference_compile.model_dump(mode="json"), "arms": {}}
    for arm in ("ordinary", "deterministic", "ai", "personalized"):
        if reference is None:
            result["arms"][arm] = {"status": "reference_compile_unavailable"}
            continue
        if arm in {"ai", "personalized"} and arm not in recommended:
            result["arms"][arm] = {"status": "strategy_snapshot_missing"}
            continue
        started = monotonic()
        strategies = problem["default_strategies"] if arm == "deterministic" else recommended.get(arm, [])
        if arm == "ordinary":
            cases = list(islice(sample_cases.values(), budget))
            warnings = []
        else:
            suite = generate(validation_request(problem, common.candidate.source, strategies, seed, budget))
            cases = suite.cases
            warnings = [item.model_dump(mode="json") for item in suite.warnings]
        generation_ms = milliseconds(started)
        if len(cases) != budget or (arm in {"ai", "personalized"} and not strategies) or warnings:
            result["arms"][arm] = {"status": "strategy_snapshot_or_case_budget_unmet", "warnings": warnings,
                                  "cases": [case.model_dump(mode="json") for case in cases]}
            continue
        started = monotonic()
        expected = [engine.runner.run(reference, case.stdin, common.limits.run_seconds) for case in cases]
        reference_execution_ms = milliseconds(started)
        runs = {}
        for ident, (submission, artifact, compilation) in mutants.items():
            request = common.model_copy(update={"candidate": submission})
            runs[ident] = run_mutant(engine, request, artifact, compilation, cases, expected)
        detected = sum(item["disposition"] == "detected" for item in runs.values())
        survived = sum(item["disposition"] == "survived" for item in runs.values())
        inconclusive = sum(item["disposition"] == "inconclusive" for item in runs.values())
        complete = bool(runs) and not inconclusive and all(
            row["verdict"] != "inconclusive" for item in runs.values() for row in item["cases"]
        ) and all(item.status == "ok" for item in expected)
        result["arms"][arm] = {
            "status": "observations_recorded", "complete": complete,
            "strategies": strategies, "generation_ms": generation_ms,
            "reference_execution_ms": reference_execution_ms,
            "cases": [case.model_dump(mode="json") for case in cases],
            "reference_runs": [item.model_dump(mode="json") for item in expected],
            "supplied_mutants": len(runs), "executable_mutants": sum(item[1] is not None for item in mutants.values()),
            "detected_mutants": detected, "surviving_mutants": survived,
            "compile_invalid_mutants": sum(item["disposition"] == "compile_invalid" for item in runs.values()),
            "inconclusive_mutants": inconclusive,
            "detection_rate": detected / (detected + survived) if detected + survived else None,
            "mutants": runs,
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("strategies", type=Path)
    parser.add_argument("--seed", type=int, action="append")
    parser.add_argument("--count", type=int, choices=range(1, 33), default=8)
    args = parser.parse_args()
    runner = DockerRunner()
    if not runner.available():
        print(json.dumps({"status": "sandbox_unavailable", "results": []}))
        return 1
    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    strategies = json.loads(args.strategies.read_text(encoding="utf-8"))
    engine = Engine(runner)
    rows = [evaluate_problem(engine, problem, strategies.get(problem["problem_id"], {}), seed, args.count)
            for seed in args.seed or [42] for problem in catalog]
    print(json.dumps({"runner": runner.identity(), "results": rows}, indent=2))
    return 0 if rows and all(item.get("complete")
                             for row in rows for item in row["arms"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
