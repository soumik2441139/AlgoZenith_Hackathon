import json
from pathlib import Path

from app.engine import Engine, generate
from app.inputs import DEFAULT_STRATEGIES, MAX_FIELD_LENGTH
from app.models import ExecutionResult, GenerateRequest
from app.product_contract import PRODUCT_COUNT_LIMIT, PRODUCT_STRATEGY_ALIASES
from evaluate_strategies import evaluate_problem


def test_machine_readable_registry_matches_runtime_and_example():
    path = Path(__file__).resolve().parents[1] / "strategy-compatibility.v1.json"
    registry = json.loads(path.read_text(encoding="utf-8"))
    assert registry["strategy_ids"] == list(DEFAULT_STRATEGIES)
    assert set(registry["strategies"]) == set(DEFAULT_STRATEGIES)
    assert registry["aliases"]["product"] == PRODUCT_STRATEGY_ALIASES
    assert registry["generation"]["max_sampled_array_elements"] == MAX_FIELD_LENGTH
    assert registry["generation"]["max_sampled_cases_per_product_request"] == PRODUCT_COUNT_LIMIT
    example = registry["examples"]["standalone_generation"]
    assert generate(GenerateRequest.model_validate(example["request"])).model_dump(mode="json") == example["response"]


class SimulatedMaxRunner:
    def identity(self):
        return "simulated-evaluation-regression"

    def compile(self, source, timeout):
        return source.encode(), ExecutionResult(status="ok")

    def run(self, artifact, stdin, timeout):
        _, *values = map(int, stdin.split())
        maximum = max([0, *values]) if artifact == b"candidate" else max(values)
        return ExecutionResult(status="ok", stdout=f"{maximum}\n")


def test_four_arm_report_matches_case_budgets_and_labels_missing_inputs():
    strategy = {"strategy_id": "all-negative-values"}
    problem = {
        "problem_id": "max-element-negative",
        "formal_schema": {"type": "int_array", "n_min": 1, "n_max": 3, "val_min": -5, "val_max": 5},
        "reference_solution": "reference",
        "flawed_candidate": "candidate",
        "default_strategies": [strategy],
        "sample_cases": [{"input": "1\n2\n"}],
        "extra_mutants": [{"mutant_id": "zero-init", "source_code": "candidate"}],
    }
    report = evaluate_problem(Engine(SimulatedMaxRunner()), problem, {"ai": [strategy]}, seed=42, count=8)
    assert report["case_budget"] == 1
    assert report["arms"]["ordinary"]["surviving_mutants"] == 1
    assert report["arms"]["deterministic"]["detected_mutants"] == 1
    ai = report["arms"]["ai"]
    assert ai["complete"]
    assert ai["detected_mutants"] == 1
    assert ai["mutants"]["zero-init"]["first_failure"]["test_index"] == 1
    assert ai["mutants"]["zero-init"]["reduction"]["replay"]["runner"] == "simulated-evaluation-regression"
    assert report["arms"]["personalized"]["status"] == "strategy_snapshot_missing"
