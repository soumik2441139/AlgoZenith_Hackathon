"""Offline regression test suite for Validation Integrity & Partial Execution Recovery (V2).

Covers all 11 mandatory scenarios without executing external sandboxes or consuming credits:
  1. Reference compilation failure
  2. Reference runtime crash
  3. Reference timeout
  4. Candidate timeout
  5. Budget exhaustion during candidate execution
  6. Budget exhaustion during reference execution
  7. Partial result persistence (ProgressiveExecutionCheckpoint)
  8. Workflow resumption
  9. Duplicate testcase prevention on resume
 10. Mixed verified candidate failures and infrastructure failures
 11. Complete aggregate verdict matrix & independent reference/candidate telemetry
"""

from __future__ import annotations

from app.verdict_integrity import (
    AggregateVerdictV2,
    CaseExecutionTelemetry,
    CaseOutcomeV2,
    ProgressiveExecutionCheckpoint,
    aggregate_validation_verdict,
    classify_case_outcome,
    merge_resumed_results,
    select_resumable_cases,
    should_admit_next_case,
)


def test_01_reference_compilation_failure_is_inconclusive_never_candidate_failure():
    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2", "t3"],
        outcomes_by_case={},
        reference_compile_status="compile_error",
        candidate_compile_status="ok",
    )
    assert summary.verdict == AggregateVerdictV2.INCONCLUSIVE
    assert summary.has_verified_counterexample is False
    assert summary.complete is False
    assert summary.reference_failures == 3
    assert summary.verified_failed_tests == 0


def test_02_reference_runtime_crash_is_reference_failure_and_inconclusive():
    oc = classify_case_outcome(
        reference_status="runtime_error",
        candidate_status="ok",
        outputs_match=False,
    )
    assert oc == CaseOutcomeV2.REFERENCE_FAILURE

    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2"],
        outcomes_by_case={"t1": CaseOutcomeV2.PASS, "t2": oc},
    )
    assert summary.verdict == AggregateVerdictV2.INCONCLUSIVE
    assert summary.has_verified_counterexample is False
    assert summary.reference_failures == 1
    assert summary.verified_failed_tests == 0


def test_03_reference_timeout_is_reference_timeout_and_inconclusive():
    oc = classify_case_outcome(
        reference_status="timeout",
        candidate_status="ok",
        outputs_match=None,
    )
    assert oc == CaseOutcomeV2.REFERENCE_TIMEOUT

    summary = aggregate_validation_verdict(
        planned_case_ids=["t1"],
        outcomes_by_case={"t1": oc},
    )
    assert summary.verdict == AggregateVerdictV2.INCONCLUSIVE
    assert summary.has_verified_counterexample is False
    assert summary.reference_failures == 1


def test_04_candidate_timeout_with_healthy_reference_is_verified_failure():
    oc = classify_case_outcome(
        reference_status="ok",
        candidate_status="timeout",
        outputs_match=None,
    )
    assert oc == CaseOutcomeV2.CANDIDATE_TIMEOUT

    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2"],
        outcomes_by_case={"t1": CaseOutcomeV2.PASS, "t2": oc},
    )
    assert summary.verdict == AggregateVerdictV2.VERIFIED_FAILURE_FOUND
    assert summary.has_verified_counterexample is True
    assert summary.verified_failed_tests == 1
    assert summary.passed_tests == 1


def test_05_budget_exhaustion_during_candidate_execution_stops_admission_and_returns_partial():
    assert should_admit_next_case(remaining_budget_seconds=12.0, estimated_case_seconds=4.0, safety_margin_seconds=5.0) is True
    assert should_admit_next_case(remaining_budget_seconds=7.0, estimated_case_seconds=4.0, safety_margin_seconds=5.0) is False

    oc_budget = classify_case_outcome(
        reference_status="ok",
        candidate_status=None,
        outputs_match=None,
        budget_exhausted=True,
    )
    assert oc_budget == CaseOutcomeV2.BUDGET_EXHAUSTED

    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2", "t3", "t4"],
        outcomes_by_case={"t1": CaseOutcomeV2.PASS, "t2": oc_budget},
        workflow_budget_exhausted=True,
    )
    assert summary.verdict == AggregateVerdictV2.PARTIALLY_COMPLETED
    assert summary.complete is False
    assert summary.passed_tests == 1
    assert summary.budget_exhausted_tests == 1
    assert summary.unexecuted_tests == 2
    assert summary.unfinished_case_ids == ["t2", "t3", "t4"]


def test_06_budget_exhaustion_during_reference_execution_never_reports_verified_failure():
    oc_budget = classify_case_outcome(
        reference_status=None,
        candidate_status=None,
        outputs_match=None,
        budget_exhausted=True,
    )
    assert oc_budget == CaseOutcomeV2.BUDGET_EXHAUSTED

    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2"],
        outcomes_by_case={"t1": oc_budget},
        workflow_budget_exhausted=True,
    )
    assert summary.verdict == AggregateVerdictV2.PARTIALLY_COMPLETED
    assert summary.has_verified_counterexample is False
    assert summary.verified_failed_tests == 0


def test_07_partial_result_persistence_checkpoint_tracks_budget_and_unfinished_cases():
    cp = ProgressiveExecutionCheckpoint(
        job_id="job_partial_1",
        planned_case_ids=["t1", "t2", "t3", "t4"],
        completed_outcomes={
            "t1": CaseOutcomeV2.PASS,
            "t2": CaseOutcomeV2.CANDIDATE_FAILURE,
            "t3": CaseOutcomeV2.BUDGET_EXHAUSTED,
        },
        preserved_counterexample_ids=["t2"],
        wall_time_budget_seconds=120.0,
        elapsed_seconds=114.0,
    )
    assert cp.remaining_budget_seconds() == 6.0
    assert should_admit_next_case(remaining_budget_seconds=cp.remaining_budget_seconds()) is False
    assert cp.unfinished_case_ids() == ["t3", "t4"]


def test_08_and_09_workflow_resumption_prevents_duplicate_testcase_execution_and_overwrites():
    planned = ["t1", "t2", "t3", "t4"]
    initial = {
        "t1": CaseOutcomeV2.PASS,
        "t2": CaseOutcomeV2.CANDIDATE_FAILURE,
        "t3": CaseOutcomeV2.BUDGET_EXHAUSTED,
    }
    to_resume = select_resumable_cases(planned, outcomes_by_case=initial)
    assert to_resume == ["t3", "t4"]  # t1 and t2 are NOT rerun

    # Even if a stale/duplicate worker attempts to overwrite t1 or t2, merge preserves them
    resumed_results = {
        "t1": CaseOutcomeV2.INFRASTRUCTURE_FAILURE,  # stale duplicate — must be ignored
        "t2": CaseOutcomeV2.PASS,                    # stale duplicate — must NOT erase verified CE
        "t3": CaseOutcomeV2.PASS,
        "t4": CaseOutcomeV2.PASS,
    }
    merged = merge_resumed_results(initial, resumed_results)
    assert merged["t1"] == CaseOutcomeV2.PASS
    assert merged["t2"] == CaseOutcomeV2.CANDIDATE_FAILURE
    assert merged["t3"] == CaseOutcomeV2.PASS
    assert merged["t4"] == CaseOutcomeV2.PASS
    assert len(merged) == 4


def test_10_mixed_verified_failure_and_infrastructure_failure_preserves_counterexample():
    summary = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2", "t3"],
        outcomes_by_case={
            "t1": CaseOutcomeV2.CANDIDATE_FAILURE,
            "t2": CaseOutcomeV2.INFRASTRUCTURE_FAILURE,
            "t3": CaseOutcomeV2.REFERENCE_FAILURE,
        },
    )
    assert summary.verdict == AggregateVerdictV2.VERIFIED_FAILURE_FOUND
    assert summary.has_verified_counterexample is True
    assert summary.complete is False
    assert summary.verified_failed_tests == 1
    assert summary.infrastructure_failures == 1
    assert summary.reference_failures == 1
    assert summary.unfinished_case_ids == ["t2"]


def test_11_aggregate_verdict_matrix_and_independent_case_telemetry():
    # Pure infrastructure failure -> INFRASTRUCTURE_FAILURE (not candidate failure)
    infra_only = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2"],
        outcomes_by_case={
            "t1": CaseOutcomeV2.INFRASTRUCTURE_FAILURE,
            "t2": CaseOutcomeV2.INFRASTRUCTURE_FAILURE,
        },
    )
    assert infra_only.verdict == AggregateVerdictV2.INFRASTRUCTURE_FAILURE
    assert infra_only.has_verified_counterexample is False

    # Candidate compile failure -> COMPILATION_FAILURE
    comp_fail = aggregate_validation_verdict(
        planned_case_ids=["t1"],
        outcomes_by_case={},
        reference_compile_status="ok",
        candidate_compile_status="compile_error",
    )
    assert comp_fail.verdict == AggregateVerdictV2.COMPILATION_FAILURE
    assert comp_fail.complete is True

    # All required cases passed -> VERIFIED_CORRECT
    all_pass = aggregate_validation_verdict(
        planned_case_ids=["t1", "t2"],
        outcomes_by_case={"t1": CaseOutcomeV2.PASS, "t2": CaseOutcomeV2.PASS},
    )
    assert all_pass.verdict == AggregateVerdictV2.VERIFIED_CORRECT
    assert all_pass.complete is True

    # Independent reference & candidate telemetry record
    telem = CaseExecutionTelemetry(
        case_id="t1",
        reference_compile_status="ok",
        candidate_compile_status="ok",
        reference_status="ok",
        candidate_status="ok",
        reference_exit_code=0,
        candidate_exit_code=0,
        reference_runtime_ms=12.4,
        candidate_runtime_ms=18.9,
        provider_startup_ms=420.0,
        reference_timed_out=False,
        candidate_timed_out=False,
        reference_output_truncated=False,
        candidate_output_truncated=False,
        cleanup_succeeded=True,
        outcome=CaseOutcomeV2.PASS,
    )
    assert telem.cleanup_succeeded is True
    assert telem.outcome == CaseOutcomeV2.PASS
