import pytest
from fastapi.testclient import TestClient

from app.main import MAX_BODY_BYTES, create_app
from app.models import ExecutionResult
from test_workflow import SimulatedRunner, request_data


class UnavailableRunner(SimulatedRunner):
    def available(self):
        return False

    def compile(self, source, timeout):
        return None, ExecutionResult(status="infrastructure_error")

    def run(self, artifact, stdin, timeout):
        pytest.fail("an unavailable runner must never execute a submission")


@pytest.fixture
def client():
    with TestClient(create_app(SimulatedRunner())) as api:
        yield api


def test_openapi_describes_versioned_endpoints(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    spec = response.json()
    assert {
        "/health", "/capabilities", "/v1/validate-input", "/v1/generate-tests",
        "/v1/validate-solution", "/v1/minimize-counterexample", "/v1/evaluate-test-suite",
    } <= set(spec["paths"])
    assert client.get("/capabilities").json()["schema_version"] == "1"


def test_generation_and_input_validation_without_sandbox():
    data = request_data()
    request = {
        "problem": data["problem"],
        "strategies": [{"id": "unsupported"}],
        "seed": 42,
        "count": 4,
    }
    with TestClient(create_app(UnavailableRunner())) as api:
        assert not api.get("/health").json()["sandbox_ready"]
        response = api.post("/v1/generate-tests", json=request)
        assert response.status_code == 200, response.text
        suite = response.json()
        assert suite["warnings"][0]["code"] == "unsupported_strategy"
        assert suite["cases"]
        assert api.post("/v1/generate-tests", json=request).json() == suite
        for case in suite["cases"]:
            case_request = {"problem": data["problem"], "stdin": case["stdin"]}
            checked = api.post("/v1/validate-input", json=case_request)
            assert checked.status_code == 200, checked.text
            assert checked.json() == {"valid": True, "canonical_stdin": case["stdin"]}


@pytest.mark.parametrize(
    ("stdin", "error_code"),
    [(None, "invalid_request"), ("2\n1\n", "invalid_input")],
)
def test_invalid_input_returns_structured_error(client, stdin, error_code):
    data = {"problem": request_data()["problem"], "stdin": stdin}
    response = client.post("/v1/validate-input", json=data)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == error_code


def test_transport_rejects_non_json_and_oversized_body(client):
    response = client.post("/v1/generate-tests", content=b"text")
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "json_required"
    response = client.post(
        "/v1/generate-tests",
        headers={"content-type": "application/json"},
        content=b" " * (MAX_BODY_BYTES + 1),
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "body_too_large"


def test_validation_without_sandbox_is_inconclusive():
    with TestClient(create_app(UnavailableRunner())) as api:
        response = api.post("/v1/validate-solution", json=request_data())
    assert response.status_code == 200
    report = response.json()
    assert report["verdict"] == "inconclusive"
    assert not report["complete"]
    assert report["error"]["code"] == "sandbox_failure"
    assert report["reference_compile"]["status"] == "infrastructure_error"
    assert report["cases"] == []


def test_validation_and_explicit_reduction_workflows(client):
    data = request_data()
    response = client.post("/v1/validate-solution", json=data)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["verdict"] == "verified_failure"
    assert report["complete"]
    assert any(case["outcome"] == "wrong_answer" for case in report["cases"])
    assert [case["case"]["id"] for case in report["cases"]] == report["replay"]["case_order"]

    original = "4\n-5 -8 -6 -20\n"
    response = client.post("/v1/minimize-counterexample", json={**data, "stdin": original})
    assert response.status_code == 200, response.text
    reduction = response.json()["counterexample"]
    assert reduction["original"]["case"]["stdin"].split() == original.split()
    assert reduction["reduced"]["outcome"] == "wrong_answer"
    assert reduction["reduced"]["candidate"]["stdout"].strip() == "0"
    assert reduction["reduced_complexity"] < reduction["original_complexity"]


def test_mutation_report_exposes_evidence_and_compile_invalid_entries(client):
    data = request_data()
    data["mutants"] = [data.pop("candidate"), {"id": "invalid", "source": "invalid"}]
    response = client.post("/v1/evaluate-test-suite", json=data)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["complete"]
    assert report["supplied"] == 2
    assert report["detected"] == report["compile_invalid"] == report["executable"] == 1
    assert report["detection_rate"] == 1
    detected = report["mutants"][0]["detected_by"]
    assert detected and set(detected) <= set(report["replay"]["case_order"])
