"""Contract alignment, controlled HTTP adapter, security, and restart persistence tests."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.adapters.service_adapters import (  # noqa: E402
    AIServiceAdapter,
    ServiceUnavailableError,
    ValidationEngineAdapter,
)
from backend.app.config.settings import Settings  # noqa: E402
from backend.app.orchestration.workflow import _mistake_fingerprint  # noqa: E402
from backend.app.schemas.contracts import (  # noqa: E402
    ClassificationStatus,
    CorrectionStatus,
    MistakeCategory,
    SCHEMA_VERSION,
    TestStrategy,
    TestVerdict,
    Verdict,
    VerificationStatus,
    WorkflowState,
)
from database.db import create_db_engine, init_db  # noqa: E402
from database.models import Problem, ValidationSession  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


def test_json_contract_enums_match_pydantic():
    contract_path = REPO_ROOT / "contracts" / "codedna_contracts_v1.json"
    spec = json.loads(contract_path.read_text(encoding="utf-8"))
    assert spec["schema_version"] == SCHEMA_VERSION
    enums = spec["enums"]

    assert set(enums["WorkflowStatus"]) == {e.value for e in WorkflowState}
    assert set(enums["Verdict"]) == {e.value for e in Verdict}
    assert set(enums["TestVerdict"]) == {e.value for e in TestVerdict}
    assert set(enums["VerificationStatus"]) == {e.value for e in VerificationStatus}
    assert set(enums["MistakeCategory"]) == {e.value for e in MistakeCategory}
    assert set(enums["ClassificationStatus"]) == {e.value for e in ClassificationStatus}
    assert set(enums["CorrectionStatus"]) == {e.value for e in CorrectionStatus}


def test_mock_and_real_mistake_fingerprints_are_isolated():
    fp_mock = _mistake_fingerprint("local-programmer", "max-element-negative", "incorrect_initialization", is_simulated=True)
    fp_real = _mistake_fingerprint("local-programmer", "max-element-negative", "incorrect_initialization", is_simulated=False)
    assert fp_mock != fp_real


def test_real_dashboard_summary_separates_simulated_counts():
    from fastapi.testclient import TestClient
    from backend.app.main import app

    with TestClient(app) as client:
        summary = client.get("/api/v1/dashboard/summary").json()
        assert "verified_failures_real" in summary
        assert "simulated_failures" in summary
        assert "real_mistakes" in summary
        assert "simulated_mistakes" in summary
        assert summary["verified_failures_real"] + summary["simulated_failures"] == summary["verified_failures_discovered"]
        assert summary["real_mistakes"] + summary["simulated_mistakes"] >= 0


def test_learner_api_does_not_expose_reference_solutions():
    from fastapi.testclient import TestClient
    from backend.app.main import app

    with TestClient(app) as client:
        probs = client.get("/api/v1/problems").json()
        assert len(probs) >= 5
        for p in probs:
            assert "reference_solution" not in p
            assert "known_counterexamples" not in p
            assert "hints" not in p
        single = client.get("/api/v1/problems/max-element-negative").json()
        assert "reference_solution" not in single
        assert "known_counterexamples" not in single


def test_fixtures_have_required_fields_and_expected_structure():
    fixtures_path = REPO_ROOT / "fixtures" / "problems.json"
    problems = json.loads(fixtures_path.read_text(encoding="utf-8"))
    assert len(problems) == 5
    for p in problems:
        for key in (
            "problem_id",
            "title",
            "statement",
            "input_format",
            "output_format",
            "constraints",
            "sample_cases",
            "reference_solution",
            "flawed_candidate",
            "known_counterexamples",
            "default_strategies",
            "hints",
        ):
            assert key in p and p[key], f"Missing {key} in {p.get('problem_id')}"
        assert "main(" in p["reference_solution"]
        assert len(p["hints"]) == 3


def test_binary_search_boundary_counterexample_regression():
    """Regression test for GitHub issue #1: 3 5 / 5 5 5 exposes early return (m=1 vs expected 0)."""
    fixtures_path = REPO_ROOT / "fixtures" / "problems.json"
    problems = json.loads(fixtures_path.read_text(encoding="utf-8"))
    prob = next(p for p in problems if p["problem_id"] == "binary-search-boundary")
    ce = prob["known_counterexamples"][0]

    assert ce["reduced_input"] == "3 5\n5 5 5"
    assert ce["expected_output"] == "0"
    assert ce["actual_output"] == "1"
    assert ce["reduced_complexity"] == len(ce["reduced_input"])

    # Source-level midpoint trace matching flawed_candidate: m = l + (r - l) // 2
    lines = ce["reduced_input"].strip().splitlines()
    n, k = map(int, lines[0].split())
    arr = list(map(int, lines[1].split()))
    assert len(arr) == n
    l, r = 0, n - 1
    found_idx = -1
    while l <= r:
        m = l + (r - l) // 2
        if arr[m] == k:
            found_idx = m
            break
        if arr[m] < k:
            l = m + 1
        else:
            r = m - 1
    assert str(found_idx) == ce["actual_output"]
    assert str(arr.index(k)) == ce["expected_output"]


def test_database_persists_across_engine_restart(tmp_path):
    db_file = tmp_path / "restart_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    eng1 = create_db_engine(db_url)
    init_db(eng1)
    with sessionmaker(bind=eng1, future=True)() as db:
        db.add(
            ValidationSession(
                session_id="ses_restart_check",
                problem_id="max-element-negative",
                profile_id="local-programmer",
                mode="programmer",
                workflow_status="completed",
                verdict="no_failure_found",
            )
        )
        db.commit()
    eng1.dispose()

    # Re-open a brand new engine against the same file (simulating restart)
    eng2 = create_db_engine(db_url)
    init_db(eng2)
    with sessionmaker(bind=eng2, future=True)() as db:
        row = db.get(ValidationSession, "ses_restart_check")
        assert row is not None
        assert row.verdict == "no_failure_found"
    eng2.dispose()


def _start_stub_server(handler_cls):
    server = HTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


class _StubServiceHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def _send_json(self, code: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "sandbox_ready": True,
                    "external_ai_enabled": True,
                    "credentials_configured": True,
                    "provider_mode": "live_configured",
                },
            )
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        if self.path == "/api/v1/analyze":
            self._send_json(
                200,
                {
                    "schema_version": SCHEMA_VERSION,
                    "suspected_weaknesses": [
                        {
                            "category": "incorrect_initialization",
                            "description": "Stub real AI suspicion.",
                            "suggested_strategy_id": "all-negative-values",
                            "verification_status": "ai_hypothesis_unverified",
                        }
                    ],
                    "recommended_strategies": [
                        {
                            "strategy_id": "all-negative-values",
                            "name": "All-Negative Domain",
                            "description": "Strict negatives",
                            "priority": 1,
                            "source": "ai",
                        }
                    ],
                    "verification_status": "ai_hypothesis_unverified",
                    "provider": "stub-real",
                    "model": "stub-model-v1",
                    "summary": "Real adapter stub response.",
                    "data_source": "real",
                    "is_simulated": False,
                },
            )
            return
        if self.path == "/api/v1/validate":
            self._send_json(
                200,
                {
                    "schema_version": SCHEMA_VERSION,
                    "verdict": "verified_failure_found",
                    "tests_executed": 10,
                    "tests_passed": 9,
                    "tests_failed": 1,
                    "tests_inconclusive": 0,
                    "results": [
                        {
                            "test_id": "real_adv_1",
                            "input_data": "1\n-5",
                            "verdict": "fail",
                            "strategy_id": "all-negative-values",
                            "execution_status": "executed",
                            "expected_output": "-5",
                            "actual_output": "0",
                        }
                    ],
                    "data_source": "real",
                    "is_simulated": False,
                },
            )
            return
        if self.path == "/api/v1/evaluate-suite":
            # Intentionally malformed response to test strict schema validation
            self._send_json(200, {"broken": True})
            return
        self._send_json(404, {"error": "unknown"})


@pytest.mark.anyio
async def test_real_http_adapters_against_controlled_server():
    server, base_url = _start_stub_server(_StubServiceHandler)
    try:
        cfg = Settings(
            ai_service_url=base_url,
            validation_engine_url=base_url,
            use_mock_ai=False,
            use_mock_validation=False,
            service_timeout_seconds=5.0,
        )
        problem = Problem(
            problem_id="max-element-negative",
            title="Max Element",
            statement="Find max",
            input_format="N then array",
            output_format="single int",
            constraints=["1 <= N <= 10^5"],
            formal_schema={"type": "int_array"},
            reference_solution="int main(){}",
            default_strategies=[],
            hints=[],
        )

        ai = AIServiceAdapter(cfg)
        h_ai = await ai.health()
        assert h_ai["status"] == "ok" and h_ai["mode"] == "real"

        analysis = await ai.analyze_submission(problem, "int main(){}", [])
        assert analysis.is_simulated is False
        assert analysis.data_source == "real"
        assert analysis.suspected_weaknesses[0].category == "incorrect_initialization"

        val = ValidationEngineAdapter(cfg)
        h_val = await val.health()
        assert h_val["status"] == "ok" and h_val["mode"] == "real"

        report = await val.validate_solution(
            problem=problem,
            source_code="int main(){}",
            strategies=[TestStrategy(strategy_id="all-negative-values", name="Neg", description="Neg")],
            test_count=10,
        )
        assert report.is_simulated is False
        assert report.verdict == Verdict.verified_failure_found
        assert report.results[0].test_id == "real_adv_1"

        # Malformed mutation report must be rejected cleanly
        with pytest.raises(ServiceUnavailableError) as exc_info:
            await val.evaluate_test_suite(
                problem=problem,
                reference_solution="int main(){}",
                mutants=[],
                strategies=[],
            )
        assert exc_info.value.structured_error.code == "VALIDATION_ENGINE_UNAVAILABLE"
    finally:
        server.shutdown()
        server.server_close()
