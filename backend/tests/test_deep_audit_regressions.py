"""Regression tests for the Independent Product Integrity & Deep Logic Audit."""

from __future__ import annotations

from pathlib import Path
import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.auth.security import rate_limiter
from backend.app.config.settings import settings
from backend.app.main import app
from backend.app.orchestration.workflow import record_mistake_from_session, run_programmer_validation
from backend.app.schemas.contracts import (
    ExecutionResult,
    MutantSummary,
    TestVerdict,
    ValidationReport,
    ValidationSessionRequest,
    Verdict,
    VerificationStatus,
)
from database.db import DEFAULT_PROFILE_ID, create_db_engine, get_db, init_db, seed_defaults
from database.models import MistakeEntity, Problem, SubmissionRecord, ValidationSession
from scripts.db_backup_and_migrate import _table_content_checksum, migrate_database


@pytest.fixture()
def audit_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "audit_test.db"
    eng = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(eng)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=eng, future=True)

    def _override():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    monkeypatch.setattr(settings, "use_mock_ai", True)
    monkeypatch.setattr(settings, "use_mock_validation", True)
    monkeypatch.setattr(settings, "cookie_secure", False)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "max_user_daily_validations", 1)
    monkeypatch.setattr(settings, "max_daily_validations", 20)
    rate_limiter.reset()
    try:
        yield db_file, eng, TestSession
    finally:
        app.dependency_overrides.clear()
        rate_limiter.reset()
        eng.dispose()


def test_revalidation_enforces_persistent_daily_quota(audit_env):
    """Finding #3: Revalidating a revision must consume the persistent daily quota."""
    client = TestClient(app)
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"email": "reval_quota@example.com", "display_name": "Reval Quota", "password": "StrongPass!123"},
    )
    assert r_reg.status_code == 201

    r1 = client.post(
        "/api/v1/validation/sessions",
        json={
            "problem_id": "max-element-negative",
            "source_code": "#include <iostream>\nint main(){int n,x,mx=0;std::cin>>n;while(n--){std::cin>>x;if(x>mx)mx=x;}std::cout<<mx;}\n",
            "test_count": 5,
            "seed": 42,
            "ai_analysis_enabled": True,
            "minimization_enabled": True,
            "mistake_prioritization_enabled": False,
        },
    )
    assert r1.status_code == 201
    session_id = r1.json()["session_id"]

    # Quota is 1/day; revalidation must be blocked with 429 rather than bypassing quota.
    r2 = client.post(
        f"/api/v1/validation/sessions/{session_id}/revalidate",
        json={"source_code": "#include <iostream>\nint main(){return 0;}\n"},
    )
    assert r2.status_code == 429
    assert "quota" in str(r2.json()["detail"]).lower()


def test_partial_programmer_validation_not_marked_completed(audit_env):
    """Finding #11: Partial programmer validation (tests_inconclusive > 0) must not be marked completed."""
    _, _, TestSession = audit_env
    db = TestSession()
    try:
        class _PartialValidationAdapter:
            class cfg:
                use_mock_validation = False

            async def validate_solution(self, **kwargs):
                return ValidationReport(
                    verdict=Verdict.no_failure_found,
                    tests_executed=3,
                    tests_passed=1,
                    tests_failed=0,
                    tests_inconclusive=2,
                    duration_ms=40,
                    results=[],
                    verification_status=VerificationStatus.verified_execution,
                    data_source="validation-engine",
                    is_simulated=False,
                )

        from backend.app.adapters.service_adapters import AIServiceAdapter

        problem = db.query(Problem).filter(Problem.problem_id == "max-element-negative").first()
        assert problem is not None
        req = ValidationSessionRequest(
            problem_id="max-element-negative",
            source_code="int main(){return 0;}",
            test_count=5,
            ai_analysis_enabled=False,
            mistake_prioritization_enabled=False,
        )
        session = asyncio.run(
            run_programmer_validation(
                db,
                problem,
                req,
                AIServiceAdapter(settings),
                _PartialValidationAdapter(),
                profile_id=DEFAULT_PROFILE_ID,
            )
        )
        assert session.workflow_status == "partially_completed"
        row = db.query(ValidationSession).filter(ValidationSession.session_id == session.session_id).first()
        assert row is not None
        assert row.workflow_status == "partially_completed"
    finally:
        db.close()


def test_curated_fixture_updates_propagate_on_reseed(audit_env):
    """Finding #12: seed_defaults must refresh curated fixtures while preserving custom problems."""
    _, _, TestSession = audit_env
    db = TestSession()
    try:
        curated = db.query(Problem).filter(Problem.problem_id == "max-element-negative").first()
        assert curated is not None
        original_flawed = curated.flawed_candidate
        curated.flawed_candidate = "// STALE FIXTURE"
        db.commit()

        seed_defaults(db)
        refreshed = db.query(Problem).filter(Problem.problem_id == "max-element-negative").first()
        assert refreshed is not None
        assert refreshed.flawed_candidate == original_flawed
    finally:
        db.close()


def test_runtime_error_and_timeout_recorded_in_mistake_memory(audit_env):
    """Finding #15: Verified runtime_error and time_limit_exceeded failures must be captured in Mistake Memory."""
    _, _, TestSession = audit_env
    db = TestSession()
    try:
        problem = db.query(Problem).filter(Problem.problem_id == "max-element-negative").first()
        assert problem is not None
        for idx, (verdict, report_verdict, expected_cat) in enumerate(
            [
                (TestVerdict.runtime_error, Verdict.runtime_error, "runtime_error"),
                (TestVerdict.time_limit_exceeded, Verdict.time_limit_exceeded, "time_limit_exceeded"),
            ]
        ):
            sub = SubmissionRecord(
                submission_id=f"sub_rt_{idx}",
                problem_id="max-element-negative",
                profile_id=DEFAULT_PROFILE_ID,
                source_code="int main(){return 0;}",
            )
            db.add(sub)
            session = ValidationSession(
                session_id=f"ses_rt_{idx}",
                submission_id=sub.submission_id,
                profile_id=DEFAULT_PROFILE_ID,
                problem_id="max-element-negative",
                mode="programmer",
                verdict=report_verdict.value,
                workflow_status="completed",
                is_simulated=False,
                data_source="validation-engine",
            )
            db.add(session)
            db.commit()

            report = ValidationReport(
                verdict=report_verdict,
                tests_executed=1,
                tests_passed=0,
                tests_failed=1,
                duration_ms=15,
                results=[
                    ExecutionResult(
                        test_id=f"t_{idx}",
                        strategy_id="all-negative-values",
                        input_data="1\n-5\n",
                        expected_output="-5",
                        actual_output="",
                        verdict=verdict,
                        execution_status=verdict.value,
                    )
                ],
                is_simulated=False,
            )
            recorded = record_mistake_from_session(db, session, problem, f"sub_rt_{idx}", report, None)
            db.commit()
            assert recorded is not None
            assert recorded.category == expected_cat

        stored = db.query(MistakeEntity).filter(MistakeEntity.profile_id == DEFAULT_PROFILE_ID).all()
        assert {"runtime_error", "time_limit_exceeded"}.issubset({m.category for m in stored})
    finally:
        db.close()


def test_migration_verifies_content_checksums_not_just_counts(audit_env, tmp_path: Path):
    """Finding #17: Database migration must verify per-table row content checksums, not just row counts."""
    db_file, _, _ = audit_env
    target_file = tmp_path / "migrated_target.db"
    src_url = f"sqlite:///{db_file.as_posix()}"
    dst_url = f"sqlite:///{target_file.as_posix()}"

    report = migrate_database(src_url, dst_url)
    assert report["verified"] is True
    assert report["tables"]["problems"]["content_verified"] is True

    # Tamper with a single field while keeping identical row count — re-running migration must detect mismatch!
    dst_eng = create_db_engine(dst_url)
    try:
        with dst_eng.begin() as conn:
            conn.execute(text("UPDATE problems SET title = 'CORRUPTED' WHERE problem_id = 'max-element-negative'"))
    finally:
        dst_eng.dispose()

    recheck = migrate_database(src_url, dst_url)
    assert recheck["verified"] is False
    assert recheck["tables"]["problems"]["count_ok"] is True
    assert recheck["tables"]["problems"]["content_verified"] is False


def test_inconclusive_mutant_summary_schema_accepted():
    """Finding #10 & Compile Status: MutantSummary must represent inconclusive/not_attempted compile states."""
    for cs in ("inconclusive", "not_attempted"):
        m = MutantSummary(
            mutant_id=f"mut-{cs}",
            name="Timeout/Uncompiled Mutant",
            category="time_limit_exceeded",
            compile_status=cs,
            detected=False,
            detected_by_test_ids=[],
            status="inconclusive",
        )
        assert m.status == "inconclusive"
        assert m.compile_status == cs


def test_partial_mutation_error_survives_backend_persistence(audit_env):
    from backend.app.orchestration.workflow import run_problem_setter_evaluation
    from backend.app.adapters.service_adapters import AIServiceAdapter
    from backend.app.schemas.contracts import MutationReport, TestSuiteEvaluateRequest

    class PartialAdapter:
        async def evaluate_test_suite(self, **kwargs):
            return MutationReport.model_validate({
                "total_mutants": 1, "executable_mutants": 0, "compilation_invalid_mutants": 0,
                "detected_mutants": 0, "surviving_mutants": 0, "inconclusive_mutants": 1,
                "complete": False, "mutation_detection_rate_available": False,
                "mutation_detection_rate": None, "tests_requested": 12,
                "tests_generated": 12, "tests_executed": 8, "mutants": [], "matrix": [],
                "is_simulated": False, "data_source": "real",
                "error": {"code": "BUDGET_EXHAUSTED", "message": "Wall-time budget ended.",
                    "service": "validation-engine", "retryable": False},
            })

    _, _, session_factory = audit_env
    with session_factory() as db:
        problem = db.get(Problem, "binary-search-boundary")
        req = TestSuiteEvaluateRequest(problem_id=problem.problem_id, mutants=[{
            "mutant_id": "m", "name": "M", "source_code": "int main(){}",
        }], test_count=12, ai_analysis_enabled=False)
        session = asyncio.run(run_problem_setter_evaluation(
            db, problem, req, AIServiceAdapter(settings), PartialAdapter(), profile_id=DEFAULT_PROFILE_ID))
        assert session.workflow_status == "partially_completed"
        assert session.verdict == "inconclusive"
        assert session.error["code"] == "BUDGET_EXHAUSTED"
        assert session.summary_metrics["tests_generated"] == 12
        assert session.summary_metrics["tests_executed"] == 8


@pytest.mark.parametrize("partial_verdict", [Verdict.partially_completed, Verdict.verified_failure_found])
def test_partial_programmer_workflow_with_partially_completed_verdict_and_zero_failures(audit_env, partial_verdict):
    """A budget-limited workflow stays partial even when an executed case verified a failure."""
    _, _, TestSession = audit_env
    db = TestSession()
    try:
        class _BudgetPartialAdapter:
            class cfg:
                use_mock_validation = False

            async def validate_solution(self, **kwargs):
                return ValidationReport(
                    verdict=partial_verdict,
                    tests_requested=20,
                    tests_generated=12,
                    tests_executed=5,
                    tests_passed=4 if partial_verdict == Verdict.verified_failure_found else 5,
                    tests_failed=1 if partial_verdict == Verdict.verified_failure_found else 0,
                    tests_inconclusive=0,
                    duration_ms=95,
                    results=[],
                    verification_status=VerificationStatus.verified_execution,
                    data_source="validation-engine",
                    is_simulated=False,
                    error={"code": "BUDGET_EXHAUSTED", "message": "Workflow budget ended.",
                           "service": "validation-engine", "retryable": False},
                )

        from backend.app.adapters.service_adapters import AIServiceAdapter

        problem = db.query(Problem).filter(Problem.problem_id == "max-element-negative").first()
        assert problem is not None
        req = ValidationSessionRequest(
            problem_id="max-element-negative",
            source_code="int main(){return 0;}",
            test_count=20,
            ai_analysis_enabled=False,
            mistake_prioritization_enabled=False,
        )
        session = asyncio.run(
            run_programmer_validation(
                db,
                problem,
                req,
                AIServiceAdapter(settings),
                _BudgetPartialAdapter(),
                profile_id=DEFAULT_PROFILE_ID,
            )
        )
        assert session.workflow_status == "partially_completed"
        assert session.summary_metrics["tests_requested"] == 20
        assert session.summary_metrics["tests_generated"] == 12
        assert session.summary_metrics["tests_executed"] == 5
    finally:
        db.close()


def test_historical_production_schema_migration_preserves_legacy_records_and_updates_curated_fixtures(
    audit_env, tmp_path: Path
):
    """Isolated historical DB copy: migration preserves legacy local-programmer records & custom problems while updating curated fixtures."""
    db_file, _, TestSession = audit_env
    db = TestSession()
    try:
        # Simulate historical production state: stale curated mutant + custom user problem + legacy session/submission
        bs = db.query(Problem).filter(Problem.problem_id == "binary-search-boundary").first()
        assert bs is not None
        bs.extra_mutants = [{"mutant_id": "m_stale", "name": "Stale", "category": "off_by_one_error", "source_code": "int main(){}"}]
        custom_prob = Problem(
            problem_id="custom-user-prob",
            title="Custom User Problem",
            statement="User authored problem",
            input_format="N",
            output_format="N",
            constraints=["1 <= N <= 10"],
            formal_schema={"type": "int_array", "n_min": 1, "n_max": 10, "val_min": 0, "val_max": 10},
            reference_solution="int main(){return 0;}",
            is_curated=False,
        )
        db.add(custom_prob)
        legacy_sub = SubmissionRecord(
            submission_id="sub_legacy_001",
            problem_id="max-element-negative",
            profile_id=DEFAULT_PROFILE_ID,
            source_code="int main(){return 0;}",
        )
        db.add(legacy_sub)
        legacy_sess = ValidationSession(
            session_id="ses_legacy_001",
            submission_id="sub_legacy_001",
            profile_id=DEFAULT_PROFILE_ID,
            problem_id="max-element-negative",
            mode="programmer",
            verdict="no_failure_found",
            workflow_status="completed",
            is_simulated=False,
            data_source="validation-engine",
        )
        db.add(legacy_sess)
        db.commit()
    finally:
        db.close()

    target_file = tmp_path / "migrated_historical.db"
    src_url = f"sqlite:///{db_file.as_posix()}"
    dst_url = f"sqlite:///{target_file.as_posix()}"

    report = migrate_database(src_url, dst_url)
    assert report["verified"] is True
    assert report["legacy_shared_profile_records"].get("validation_sessions", 0) >= 1

    # Re-run versioned seed_defaults on migrated DB: curated fixture refreshes, custom problem & legacy records stay intact!
    dst_eng = create_db_engine(dst_url)
    DstSession = sessionmaker(autocommit=False, autoflush=False, bind=dst_eng, future=True)
    with DstSession() as dst_db:
        seed_defaults(dst_db)
        refreshed_bs = dst_db.get(Problem, "binary-search-boundary")
        assert refreshed_bs is not None
        assert any(m["mutant_id"] == "m_miss_last" for m in refreshed_bs.extra_mutants)
        preserved_custom = dst_db.get(Problem, "custom-user-prob")
        assert preserved_custom is not None and preserved_custom.title == "Custom User Problem"
        preserved_sess = dst_db.get(ValidationSession, "ses_legacy_001")
        assert preserved_sess is not None and preserved_sess.profile_id == DEFAULT_PROFILE_ID
    dst_eng.dispose()
