import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import ExecutionResult
from app.product_contract import _product_limits


def test_modal_cold_start_compile_budget_remains_bounded(monkeypatch):
    monkeypatch.setenv("CODEDNA_PRODUCT_WALL_SECONDS", "120")
    monkeypatch.setenv("CODEDNA_EXECUTION_PROVIDER", "modal")
    modal_limits = _product_limits(False)
    assert modal_limits.compile_seconds == 30
    assert modal_limits.wall_seconds == 120
    monkeypatch.setenv("CODEDNA_EXECUTION_PROVIDER", "docker")
    assert _product_limits(False).compile_seconds == 15


def product_request():
    return {
        "problem_id": "max-element-negative",
        "formal_schema": {"type": "int_array", "n_min": 1, "n_max": 100000,
                          "val_min": -1000000000, "val_max": 1000000000},
        "constraints": ["1 <= N <= 100000", "-10^9 <= A[i] <= 10^9"],
        "reference_solution": "REFERENCE",
        "strategies": [{"strategy_id": "all-negative-values", "name": "All-negative domain",
                        "description": "Target initialization bugs.", "priority": 1,
                        "target_category": "incorrect_initialization", "source": "deterministic", "parameters": {}}],
        "test_count": 5,
        "seed": 42,
    }


class SimulatedProductRunner:
    def available(self):
        return True

    def identity(self):
        return "simulated-product-contract"

    def compile(self, source, timeout):
        if source == "INVALID":
            return None, ExecutionResult(status="compile_error", stderr="test compiler diagnostic")
        return source.encode(), ExecutionResult(status="ok")

    def run(self, artifact, stdin, timeout):
        values = [int(value) for value in stdin.split()[1:]]
        if artifact == b"UNAVAILABLE":
            return ExecutionResult(status="infrastructure_error")
        result = max([0, *values]) if artifact == b"CANDIDATE" else max(values)
        return ExecutionResult(status="ok", stdout=f"{result}\n")


class UnavailableRunner(SimulatedProductRunner):
    def available(self):
        return False

    def identity(self):
        return "docker-unavailable"

    def compile(self, source, timeout):
        return None, ExecutionResult(status="infrastructure_error")

    def run(self, artifact, stdin, timeout):
        pytest.fail("unavailable sandbox must fail closed before execution")


def test_product_validate_exact_request_and_serialization():
    payload = {**product_request(), "candidate_solution": "CANDIDATE", "minimization_enabled": True}
    with TestClient(create_app(SimulatedProductRunner())) as client:
        response = client.post("/api/v1/validate", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["schema_version"] == "1.0.0"
    assert body["verdict"] == "verified_failure_found"
    assert body["tests_executed"] == 5
    assert body["tests_failed"] > 0
    assert body["is_simulated"]
    assert "all-negative-values" in body["strategies_used"]
    results = [item for item in body["results"] if item["verdict"] == "fail"]
    assert all(item["execution_status"] and item["test_id"] and item["input_data"] for item in results)
    reduced = next(item for item in results if item["counterexample"])
    counter = reduced["counterexample"]
    assert counter["reduction_succeeded"] and reduced["observed_case_id"] != reduced["test_id"]
    assert reduced["input_data"] == counter["reduced_input"]
    assert int(reduced["expected_output"]) == max(map(int, reduced["input_data"].split()[1:]))
    assert reduced["expected_output"] != str(max(map(int, counter["original_input"].split()[1:])))


def test_product_honors_minimization_flag_and_fails_closed():
    payload = {**product_request(), "candidate_solution": "CANDIDATE", "minimization_enabled": False}
    with TestClient(create_app(SimulatedProductRunner())) as client:
        report = client.post("/api/v1/validate", json=payload).json()
        assert report["verdict"] == "verified_failure_found"
        assert all(not item.get("counterexample") for item in report["results"])
    with TestClient(create_app(UnavailableRunner())) as client:
        assert not client.get("/health").json()["sandbox_ready"]
        report = client.post("/api/v1/validate", json=payload).json()
        assert report["verdict"] == "infrastructure_failure"
        assert report["results"] == [] and report["tests_executed"] == 0
        assert report["tests_generated"] == payload["test_count"]
        assert report["error"]["service"] == "validation-engine"
        assert report["data_source"] == "real" and not report["is_simulated"]
        response = client.post("/api/v1/evaluate-suite", json={
            **product_request(), "mutants": [{"mutant_id": "mutant", "name": "test",
                                              "source_code": "CANDIDATE"}],
        })
        assert response.status_code == 200, response.text
        unavailable = response.json()
        assert unavailable["complete"] is False
        assert unavailable["error"]["code"] == "SANDBOX_FAILURE"
        assert unavailable["tests_executed"] == 0
        assert unavailable["mutation_detection_rate"] is None
        assert unavailable["mutants"][0]["compile_status"] == "not_attempted"


def test_product_mutation_matrix_and_non_executable_mutants():
    payload = {**product_request(), "mutants": [
        {"mutant_id": "wrong", "name": "Wrong", "source_code": "CANDIDATE"},
        {"mutant_id": "control", "name": "Control", "source_code": "REFERENCE"},
        {"mutant_id": "invalid", "name": "Invalid", "source_code": "INVALID"},
    ]}
    with TestClient(create_app(SimulatedProductRunner())) as client:
        response = client.post("/api/v1/evaluate-suite", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["total_mutants"], body["detected_mutants"], body["surviving_mutants"],
            body["compilation_invalid_mutants"]) == (3, 1, 1, 1)
    assert body["mutation_detection_rate"] == 50
    assert any(row["cells"]["wrong"] == "detected" for row in body["matrix"])


def test_partial_mutation_preserves_evidence_and_error_for_product():
    payload = {**product_request(), "mutants": [
        {"mutant_id": "wrong", "name": "Wrong", "source_code": "CANDIDATE"},
        {"mutant_id": "pending", "name": "Pending", "source_code": "UNAVAILABLE"},
    ]}
    with TestClient(create_app(SimulatedProductRunner())) as client:
        response = client.post("/api/v1/evaluate-suite", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["complete"] is False
    assert body["error"]["code"] == "SANDBOX_FAILURE"
    assert body["inconclusive_mutants"] > 0
    assert len(body["mutants"]) == 2
    assert body["matrix"]


def test_product_schema_rejects_non_declarative_schema():
    payload = {**product_request(), "candidate_solution": "CANDIDATE", "minimization_enabled": True}
    payload["formal_schema"] = {"type": "graph"}
    with TestClient(create_app(SimulatedProductRunner())) as client:
        response = client.post("/api/v1/validate", json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["service"] == "validation-engine"


def test_mutation_budget_exhaustion_returns_partial_reference_evidence(monkeypatch):
    import app.engine as engine_module
    clock = [0.0]
    monkeypatch.setattr(engine_module, "monotonic", lambda: clock[0])

    class SlowRunner(SimulatedProductRunner):
        def compile(self, source, timeout):
            clock[0] += 1
            return super().compile(source, timeout)

        def run(self, artifact, stdin, timeout):
            clock[0] += 1
            return super().run(artifact, stdin, timeout)

    monkeypatch.setenv("CODEDNA_PRODUCT_WALL_SECONDS", "12")
    payload = {**product_request(), "test_count": 12, "mutants": [
        {"mutant_id": "pending", "name": "Pending", "source_code": "CANDIDATE"},
    ]}
    with TestClient(create_app(SlowRunner())) as client:
        response = client.post("/api/v1/evaluate-suite", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["complete"] is False
    assert body["error"]["code"] == "BUDGET_EXHAUSTED"
    assert body["tests_generated"] == 12
    assert 0 < body["tests_executed"] < 12
    assert body["mutants"][0]["compile_status"] == "not_attempted"
    assert body["matrix"] and body["mutation_detection_rate"] is None


def test_product_rejects_unsupported_strategy_parameters():
    payload = {**product_request(), "candidate_solution": "CANDIDATE"}
    payload["strategies"][0]["parameters"] = {"size": 20}
    with TestClient(create_app(SimulatedProductRunner())) as client:
        response = client.post("/api/v1/validate", json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["service"] == "validation-engine"


def test_sagnik_response_models_validate_http_payloads(monkeypatch):
    root = os.getenv("CODEDNA_PRODUCT_ROOT")
    if not root:
        pytest.skip("set CODEDNA_PRODUCT_ROOT to the Sagnik source export")
    monkeypatch.syspath_prepend(root)
    from backend.app.schemas.contracts import MutationReport, ValidationReport

    catalog = json.loads((Path(root) / "fixtures" / "problems.json").read_text(encoding="utf-8"))
    challenge = next(item for item in catalog if item["problem_id"] == "max-element-negative")
    product = {key: challenge[key] for key in ("problem_id", "formal_schema", "constraints", "reference_solution")}
    product.update({"reference_solution": "REFERENCE", "strategies": challenge["default_strategies"],
                    "test_count": 6, "seed": 42})
    with TestClient(create_app(SimulatedProductRunner())) as client:
        validated = client.post("/api/v1/validate", json={**product, "candidate_solution": "CANDIDATE",
                                                         "minimization_enabled": True})
        evaluated = client.post("/api/v1/evaluate-suite", json={**product, "mutants": [
            {"mutant_id": "wrong", "name": "Wrong", "source_code": "CANDIDATE"},
        ]})
    assert validated.status_code == evaluated.status_code == 200, (validated.text, evaluated.text)
    assert ValidationReport.model_validate(validated.json()).tests_failed > 0
    assert MutationReport.model_validate(evaluated.json()).detected_mutants == 1
