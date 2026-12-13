"""Automated Pytest suite for CodeDNA backend API, orchestration, fallback, and persistence."""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Use isolated temporary SQLite database for tests
TEST_DB = REPO_ROOT / "backend" / "tests" / "test_codedna.db"
if TEST_DB.exists():
    TEST_DB.unlink()
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
os.environ["USE_MOCK_AI"] = "true"
os.environ["USE_MOCK_VALIDATION"] = "true"

from fastapi.testclient import TestClient  # noqa: E402
from backend.app.config.settings import settings  # noqa: E402
from backend.app.main import app  # noqa: E402


def _get_client() -> TestClient:
    return TestClient(app)


def test_health_and_problems():
    with _get_client() as client:
        r = client.get("/api/v1/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        probs = client.get("/api/v1/problems")
        assert probs.status_code == 200
        data = probs.json()
        assert len(data) == 5
        ids = {p["problem_id"] for p in data}
        assert "max-element-negative" in ids
        assert "array-sum-overflow" in ids


def test_programmer_workflow_failure_and_revalidation():
    with _get_client() as client:
        prob = client.get("/api/v1/problems/max-element-negative").json()
        # Submit flawed candidate
        res = client.post(
            "/api/v1/validation/sessions",
            json={
                "problem_id": "max-element-negative",
                "source_code": prob["flawed_candidate"],
                "test_count": 20,
                "seed": 42,
            },
        )
        assert res.status_code == 201
        session = res.json()
        assert session["verdict"] == "verified_failure_found"
        assert session["is_simulated"] is True
        failing = [t for t in session["results"] if t["verdict"] == "fail"]
        assert len(failing) == 1
        assert failing[0]["counterexample"]["reduced_input"] == "1\n-1"

        # Verify hints endpoint
        hints = client.get(f"/api/v1/validation/sessions/{session['session_id']}/hints")
        assert hints.status_code == 200
        assert len(hints.json()["hints"]) == 3

        # Revalidate with fixed candidate
        fixed_code = (
            "#include <iostream>\nusing namespace std;\n"
            "int main(){int n;cin>>n;long long mx;cin>>mx;"
            "for(int i=1;i<n;i++){long long x;cin>>x;if(x>mx)mx=x;}cout<<mx<<'\\n';}"
        )
        reval = client.post(
            f"/api/v1/validation/sessions/{session['session_id']}/revalidate",
            json={"source_code": fixed_code, "test_count": 20, "seed": 42},
        )
        assert reval.status_code == 201
        new_session = reval.json()["new_session"]
        assert new_session["verdict"] == "no_failure_found"
        assert new_session["submission"]["revision_number"] == 2


def test_mistake_memory_and_deduplication():
    with _get_client() as client:
        prob = client.get("/api/v1/problems/max-element-negative").json()
        res = client.post(
            "/api/v1/validation/sessions",
            json={
                "problem_id": "max-element-negative",
                "source_code": prob["flawed_candidate"],
                "test_count": 10,
                "seed": 42,
            },
        )
        assert res.status_code == 201
        before = client.get("/api/v1/mistakes").json()
        assert len(before) >= 1
        mst = before[0]
        upd = client.patch(
            f"/api/v1/mistakes/{mst['mistake_id']}",
            json={"correction_status": "resolved", "classification_status": "confirmed"},
        )
        assert upd.status_code == 200
        assert upd.json()["correction_status"] == "resolved"


def test_problem_setter_mutation_evaluation_and_export():
    with _get_client() as client:
        prob = client.get("/api/v1/problems/array-sum-overflow").json()
        mutants = list(prob["extra_mutants"])
        mutants.append(
            {
                "mutant_id": "m_invalid",
                "name": "Broken Syntax Mutant",
                "category": "unclassified_failure",
                "source_code": "#error broken code",
            }
        )
        res = client.post(
            "/api/v1/test-suites/evaluate",
            json={"problem_id": "array-sum-overflow", "mutants": mutants, "test_count": 20},
        )
        assert res.status_code == 201
        data = res.json()
        mut = data["mutation_report"]
        assert mut["total_mutants"] == len(mutants)
        assert mut["compilation_invalid_mutants"] == 1
        assert mut["executable_mutants"] == len(mutants) - 1
        assert len(mut["matrix"]) > 0

        for fmt in ("json", "txt", "md"):
            exp = client.get(f"/api/v1/test-suites/{data['session_id']}/export?format={fmt}")
            assert exp.status_code == 200
            assert len(exp.text) > 10


def test_validation_engine_unavailable_fails_closed():
    original_mock_val = settings.use_mock_validation
    original_url = settings.validation_engine_url
    try:
        settings.use_mock_validation = False
        settings.validation_engine_url = "http://127.0.0.1:59999"
        with _get_client() as client:
            res = client.post(
                "/api/v1/validation/sessions",
                json={
                    "problem_id": "max-element-negative",
                    "source_code": "#include <iostream>\nint main(){return 0;}",
                    "test_count": 10,
                },
            )
            assert res.status_code == 201
            session = res.json()
            assert session["verdict"] == "infrastructure_failure"
            assert session["summary_metrics"]["tests_executed"] == 0
            assert session["error"]["code"] == "VALIDATION_ENGINE_UNAVAILABLE"
    finally:
        settings.use_mock_validation = original_mock_val
        settings.validation_engine_url = original_url


def test_ai_unavailable_still_runs_deterministic_validation():
    original_mock_ai = settings.use_mock_ai
    original_ai_url = settings.ai_service_url
    try:
        settings.use_mock_ai = False
        settings.ai_service_url = "http://127.0.0.1:59998"
        with _get_client() as client:
            prob = client.get("/api/v1/problems/max-element-negative").json()
            res = client.post(
                "/api/v1/validation/sessions",
                json={
                    "problem_id": "max-element-negative",
                    "source_code": prob["flawed_candidate"],
                    "test_count": 15,
                    "ai_analysis_enabled": True,
                },
            )
            assert res.status_code == 201
            session = res.json()
            assert session["service_status"]["ai_service"] == "unavailable"
            assert session["verdict"] == "verified_failure_found"
            assert session["workflow_status"] == "partially_completed"
    finally:
        settings.use_mock_ai = original_mock_ai
        settings.ai_service_url = original_ai_url
