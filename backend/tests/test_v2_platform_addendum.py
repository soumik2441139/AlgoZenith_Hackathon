"""Comprehensive offline tests for CodeDNA V2 Backend Platform Addendum:
- Feature Flags
- Intelligent Execution Scheduler (priority, anti-starvation aging, concurrency caps, backpressure)
- Durable Workflow State Machine & Progressive Events
- Competitive Companion Import (bounds, XSS/scheme rejection, deduplication)
- GitHub Read-Only Connector (HMAC-SHA256 webhook verification, C++ file filtering)
- Azure Blob Storage Adapter (TLS/bounds/fail-closed contract, zero Cloudflare R2)
"""

from __future__ import annotations

import hashlib
import hmac
import pytest

from backend.app.config.feature_flags import FeatureFlags, get_feature_flags
from backend.app.integrations import (
    AzureBlobStorageAdapter,
    CompetitiveCompanionValidationError,
    build_default_integration_registry,
    filter_cpp_tree_entries,
    normalize_competitive_companion_payload,
    verify_github_webhook_signature,
)
from backend.app.integrations.azure_blob_storage import StorageProviderError
from backend.app.orchestration.scheduler import (
    ExecutionScheduler,
    PriorityClass,
    SchedulerLimits,
)
from backend.app.orchestration.workflow_state_machine import (
    InvalidStateTransitionError,
    ProgressEventType,
    WorkflowProgressTracker,
    WorkflowStateV2,
    validate_transition,
)


# ---------------------------------------------------------------------------
# 1. Feature Flags
# ---------------------------------------------------------------------------


def test_feature_flags_safe_defaults(monkeypatch):
    for key in [
        "FF_BATCH_EXECUTION",
        "FF_COMPILE_CACHE",
        "FF_INTELLIGENT_SCHEDULER",
        "FF_ASYNC_MINIMIZATION",
        "FF_PROGRESSIVE_EVENTS",
        "FF_EVIDENCE_AI_V2",
        "FF_PROVIDER_AUTO_SELECT",
    ]:
        monkeypatch.delenv(key, raising=False)

    flags = get_feature_flags()
    assert isinstance(flags, FeatureFlags)
    assert flags.batch_execution is True
    assert flags.compile_cache is False
    assert flags.provider_auto_select is False


# ---------------------------------------------------------------------------
# 2. Execution Scheduler: Priority, Aging, Concurrency & Backpressure
# ---------------------------------------------------------------------------


def test_scheduler_enforces_priority_and_per_user_fairness():
    scheduler = ExecutionScheduler(
        SchedulerLimits(
            max_global_active=4,
            max_per_user_active=1,
            max_per_provider_active=4,
            max_queue_depth=10,
        )
    )
    assert scheduler.admit("j1", "u1", "modal", PriorityClass.BATCH_REEVALUATION, now=0.0).admitted
    assert scheduler.admit("j2", "u1", "modal", PriorityClass.INTERACTIVE_FAST, now=1.0).admitted
    assert scheduler.admit("j3", "u2", "modal", PriorityClass.INTERACTIVE_STANDARD, now=2.0).admitted

    first = scheduler.dispatch_next(now=3.0)
    assert first is not None and first.job_id == "j2"  # Highest priority

    # u1 already has 1 active job (cap=1), so u2's job must dispatch next
    second = scheduler.dispatch_next(now=3.0)
    assert second is not None and second.job_id == "j3"

    # u1 is still capped; j1 cannot dispatch until j2 completes
    assert scheduler.dispatch_next(now=3.0) is None
    assert scheduler.complete("j2") is True

    third = scheduler.dispatch_next(now=4.0)
    assert third is not None and third.job_id == "j1"


def test_scheduler_anti_starvation_aging_promotes_waiting_job():
    scheduler = ExecutionScheduler(
        SchedulerLimits(aging_interval_seconds=10.0, max_aging_boost=2)
    )
    scheduler.admit("old_bg", "u1", "docker", PriorityClass.BACKGROUND_MINIMIZATION, now=0.0)
    scheduler.admit("new_std", "u2", "docker", PriorityClass.INTERACTIVE_STANDARD, now=25.0)

    # At t=25s, old_bg has waited 25s -> boost=2.0 -> effective priority = 4 - 2 = 2.0 (tie broken by earlier enqueued_at)
    chosen = scheduler.dispatch_next(now=25.0)
    assert chosen is not None and chosen.job_id == "old_bg"


def test_scheduler_returns_honest_backpressure_when_queue_full():
    scheduler = ExecutionScheduler(SchedulerLimits(max_queue_depth=2))
    assert scheduler.admit("j1", "u1", "modal", now=0.0).admitted is True
    assert scheduler.admit("j2", "u2", "modal", now=1.0).admitted is True
    overflow = scheduler.admit("j3", "u3", "modal", now=2.0)
    assert overflow.admitted is False
    assert "saturated" in overflow.reason.lower()


# ---------------------------------------------------------------------------
# 3. Durable Workflow State Machine & Progressive Events
# ---------------------------------------------------------------------------


def test_workflow_state_machine_valid_and_illegal_transitions():
    tracker = WorkflowProgressTracker("job-123")
    e1 = tracker.transition(
        WorkflowStateV2.DISPATCHED,
        ProgressEventType.JOB_DISPATCHED,
        "Dispatched to execution worker",
    )
    assert e1.sequence == 1
    assert tracker.state == WorkflowStateV2.DISPATCHED

    tracker.transition(WorkflowStateV2.COMPILING, ProgressEventType.COMPILE_STARTED, "Compiling C++17")
    tracker.transition(WorkflowStateV2.EXECUTING, ProgressEventType.BATCH_STARTED, "Running batch")
    tracker.transition(WorkflowStateV2.COMPLETED, ProgressEventType.WORKFLOW_FINISHED, "Completed")

    # Terminal state cannot transition further
    with pytest.raises(InvalidStateTransitionError):
        validate_transition(WorkflowStateV2.COMPLETED, WorkflowStateV2.EXECUTING)


# ---------------------------------------------------------------------------
# 4. Competitive Companion Import
# ---------------------------------------------------------------------------


def test_competitive_companion_normalization_and_duplicate_detection():
    payload = {
        "name": "A. Two Sum Edge Cases",
        "group": "Codeforces - Round 999",
        "url": "https://codeforces.com/contest/1999/problem/A",
        "timeLimit": 2000,
        "memoryLimit": 256,
        "tests": [
            {"input": "2\n1 2\n", "output": "3\n"},
        ],
    }
    first = normalize_competitive_companion_payload(payload)
    assert first.suggested_slug == "a-two-sum-edge-cases"
    assert first.duplicate_detected is False
    assert len(first.sample_cases) == 1

    second = normalize_competitive_companion_payload(
        payload,
        existing_fingerprints={first.import_fingerprint},
    )
    assert second.duplicate_detected is True


def test_competitive_companion_rejects_unsafe_url_and_oversized_tests():
    with pytest.raises(CompetitiveCompanionValidationError):
        normalize_competitive_companion_payload(
            {"name": "XSS", "url": "javascript:alert(1)", "tests": []}
        )

    with pytest.raises(CompetitiveCompanionValidationError):
        normalize_competitive_companion_payload(
            {
                "name": "Too Many Tests",
                "tests": [{"input": "1", "output": "1"} for _ in range(25)],
            }
        )


# ---------------------------------------------------------------------------
# 5. GitHub Read-Only Connector (HMAC Webhook & Safe C++ Discovery)
# ---------------------------------------------------------------------------


def test_github_webhook_hmac_verification():
    secret = "whsec_test_secret_123"
    body = b'{"action":"opened"}'
    valid_sig = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()

    assert verify_github_webhook_signature(body, valid_sig, secret) is True
    assert verify_github_webhook_signature(body, "sha256=deadbeef", secret) is False
    assert verify_github_webhook_signature(body, None, secret) is False


def test_github_cpp_tree_filter_blocks_traversal_and_non_cpp():
    entries = [
        {"type": "blob", "path": "solutions/two_sum.cpp", "sha": "aaa", "size": 1200},
        {"type": "blob", "path": "../etc/passwd.cpp", "sha": "bbb", "size": 100},
        {"type": "blob", "path": "README.md", "sha": "ccc", "size": 500},
        {"type": "tree", "path": "solutions", "sha": "ddd", "size": 0},
    ]
    found = filter_cpp_tree_entries(entries)
    assert len(found) == 1
    assert found[0].path == "solutions/two_sum.cpp"


# ---------------------------------------------------------------------------
# 6. Azure Blob Storage Adapter & Integration Registry (Zero Cloudflare R2)
# ---------------------------------------------------------------------------


def test_azure_blob_adapter_enforces_https_and_fails_closed():
    insecure = AzureBlobStorageAdapter(account_url="http://insecure.blob.core.windows.net")
    with pytest.raises(StorageProviderError):
        insecure.put_object("backups/test.bin", b"data")

    unconfigured = AzureBlobStorageAdapter(account_url="", connection_string="")
    with pytest.raises(StorageProviderError):
        unconfigured.put_object("backups/test.bin", b"data")

    oversized = AzureBlobStorageAdapter(
        account_url="https://codedna.blob.core.windows.net",
        max_artifact_bytes=16,
    )
    with pytest.raises(StorageProviderError):
        oversized.put_object("backups/big.bin", b"x" * 32)


def test_default_integration_registry_contains_no_r2():
    registry = build_default_integration_registry()
    statuses = registry.list_statuses()
    ids = {s["integration_id"] for s in statuses}
    assert ids == {"competitive_companion", "github_readonly", "azure_blob_storage"}
    assert all("r2" not in s["integration_id"] for s in statuses)


# ---------------------------------------------------------------------------
# 7. Validation Integrity V2: Workflow & DB-Level Crash Recovery / Non-Overwrite
# ---------------------------------------------------------------------------


def test_workflow_integrity_reference_failure_and_candidate_timeout_classification():
    from backend.app.orchestration.workflow import _compute_integrity_breakdown, _reconcile_verdict
    from backend.app.schemas.contracts import ExecutionResult, TestVerdict, ValidationReport, Verdict

    # Reference failure must NEVER be classified as verified_failure_found
    ref_fail_report = ValidationReport(
        verdict=Verdict.verified_failure_found,  # even if upstream misreported
        tests_requested=2,
        tests_generated=2,
        tests_executed=2,
        tests_passed=1,
        tests_failed=0,
        tests_inconclusive=1,
        results=[
            ExecutionResult(
                test_id="t1",
                strategy_id="boundary",
                input_data="1",
                expected_output="1",
                actual_output="1",
                verdict=TestVerdict.pass_,
                execution_status="ok",
            ),
            ExecutionResult(
                test_id="t2",
                strategy_id="boundary",
                input_data="2",
                expected_output=None,
                actual_output="2",
                verdict=TestVerdict.inconclusive,
                execution_status="reference_runtime_error",
            ),
        ],
    )
    breakdown = _compute_integrity_breakdown(ref_fail_report, tests_requested=2)
    assert breakdown["tests_reference_failed"] == 1
    assert breakdown["counterexample_verified"] is False
    assert _reconcile_verdict(ref_fail_report, breakdown) == Verdict.inconclusive

    # Candidate timeout with healthy reference IS a verified candidate failure
    cand_tle_report = ValidationReport(
        verdict=Verdict.verified_failure_found,
        tests_requested=1,
        tests_generated=1,
        tests_executed=1,
        tests_passed=0,
        tests_failed=1,
        tests_inconclusive=0,
        results=[
            ExecutionResult(
                test_id="t1",
                strategy_id="stress",
                input_data="100000",
                expected_output="42",
                actual_output="",
                verdict=TestVerdict.time_limit_exceeded,
                execution_status="candidate_timeout",
            ),
        ],
    )
    tle_breakdown = _compute_integrity_breakdown(cand_tle_report, tests_requested=1)
    assert tle_breakdown["counterexample_verified"] is True
    assert _reconcile_verdict(cand_tle_report, tle_breakdown) == Verdict.verified_failure_found


def test_async_finalization_db_crash_recovery_and_non_overwrite(tmp_path):
    import asyncio
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.app.adapters.service_adapters import AIServiceAdapter
    from backend.app.config.settings import Settings
    from backend.app.orchestration.workflow import finalize_programmer_async_job
    from backend.app.schemas.contracts import (
        ExecutionResult,
        TestVerdict,
        ValidationReport,
        Verdict,
        WorkflowState,
    )
    from database.models import Base, Problem, SubmissionRecord, TestResultRecord, ValidationSession

    db_url = f"sqlite:///{tmp_path / 'recovery.db'}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        problem = Problem(
            problem_id="p_recov",
            title="Recovery Test",
            statement="Test recovery statement",
            input_format="Single integer n",
            output_format="Single integer",
            constraints=["1 <= n <= 10"],
            formal_schema={},
            sample_cases=[],
            reference_solution="int main(){return 0;}",
            default_strategies=[],
            hints=[],
        )
        db.add(problem)
        sub = SubmissionRecord(
            submission_id="sub_recov",
            problem_id="p_recov",
            profile_id="prof_recov",
            language="cpp17",
            source_code="int main(){return 0;}",
        )
        db.add(sub)
        sess = ValidationSession(
            session_id="ses_recov",
            submission_id="sub_recov",
            problem_id="p_recov",
            profile_id="prof_recov",
            mode="programmer",
            workflow_status=WorkflowState.validating.value,
            config={"test_count": 2},
            stages=[],
            service_status={},
        )
        db.add(sess)
        db.commit()

        ai_adapter = AIServiceAdapter(Settings(use_mock_ai=True, use_mock_validation=True))

        # Worker A persists testcase t1 (PASS) and hits budget exhaustion before t2
        worker_a_report = ValidationReport(
            verdict=Verdict.partially_completed,
            tests_requested=2,
            tests_generated=2,
            tests_executed=1,
            tests_passed=1,
            tests_failed=0,
            tests_inconclusive=0,
            results=[
                ExecutionResult(
                    test_id="t1",
                    strategy_id="boundary",
                    input_data="1",
                    expected_output="1",
                    actual_output="1",
                    verdict=TestVerdict.pass_,
                    execution_status="ok",
                ),
            ],
        ).model_dump()
        s1 = asyncio.run(
            finalize_programmer_async_job(
                db,
                session_id="ses_recov",
                problem=problem,
                raw_engine_report=worker_a_report,
                ai_adapter=ai_adapter,
                workflow_meta={"ai_analysis_enabled": False, "test_count": 2, "seed": 42},
            )
        )
        assert s1 is not None
        assert s1.verdict == Verdict.partially_completed.value
        assert s1.workflow_status == WorkflowState.partially_completed.value
        assert db.query(TestResultRecord).filter(TestResultRecord.session_id == "ses_recov").count() == 1

        # Worker B resumes and delivers t2 (verified candidate failure) + stale duplicate t1
        worker_b_report = ValidationReport(
            verdict=Verdict.verified_failure_found,
            tests_requested=2,
            tests_generated=2,
            tests_executed=1,
            tests_passed=0,
            tests_failed=1,
            tests_inconclusive=0,
            results=[
                ExecutionResult(
                    test_id="t1",
                    strategy_id="boundary",
                    input_data="1",
                    expected_output=None,
                    actual_output=None,
                    verdict=TestVerdict.inconclusive,
                    execution_status="infrastructure_error",  # stale duplicate must NOT overwrite t1 PASS
                ),
                ExecutionResult(
                    test_id="t2",
                    strategy_id="boundary",
                    input_data="2",
                    expected_output="2",
                    actual_output="3",
                    verdict=TestVerdict.fail,
                    execution_status="ok",
                ),
            ],
        ).model_dump()
        s2 = asyncio.run(
            finalize_programmer_async_job(
                db,
                session_id="ses_recov",
                problem=problem,
                raw_engine_report=worker_b_report,
                ai_adapter=ai_adapter,
                workflow_meta={"ai_analysis_enabled": False, "test_count": 2, "seed": 42},
            )
        )
        assert s2 is not None
        assert s2.verdict == Verdict.verified_failure_found.value
        assert s2.workflow_status == WorkflowState.completed.value
        records = db.query(TestResultRecord).filter(TestResultRecord.session_id == "ses_recov").all()
        assert len(records) == 2
        by_id = {r.test_id: r for r in records}
        assert by_id["t1"].verdict == "pass"  # preserved!
        assert by_id["t2"].verdict == "fail"

        # Stale Worker C tries to overwrite completed verified_failure_found with infrastructure_failure
        s3 = asyncio.run(
            finalize_programmer_async_job(
                db,
                session_id="ses_recov",
                problem=problem,
                raw_engine_report=None,
                ai_adapter=ai_adapter,
                workflow_meta={"ai_analysis_enabled": False, "test_count": 2, "seed": 42},
                engine_error={"code": "STALE_WORKER", "message": "Stale timeout"},
            )
        )
        assert s3 is not None
        assert s3.verdict == Verdict.verified_failure_found.value
        assert s3.workflow_status == WorkflowState.completed.value
        assert db.query(TestResultRecord).filter(TestResultRecord.session_id == "ses_recov").count() == 2
    finally:
        db.close()
        engine.dispose()
