"""Phase 5 — Evidence-Driven AI Diagnosis & Verdict-Immutability Regression Tests."""

from __future__ import annotations

from app.explanations.evidence_diagnosis import (
    build_bounded_evidence_prompt,
    build_evidence_diagnosis,
    enforce_verdict_immutability,
)
from app.schemas import (
    Counterexample,
    ExecutionResult,
    ExecutionStatus,
    FailureKind,
    GenerationInfo,
    GenerationKind,
    InputValidity,
    ProblemSpec,
    Provenance,
    ReductionInfo,
    ReductionStatus,
    ResourceLimits,
    Submission,
    TestCase,
    ValidationReport,
    Verdict,
)


def test_evidence_driven_ai_diagnosis_separates_facts_from_hypotheses_and_guards_verdict():
    problem = ProblemSpec(
        problem_id="max-element-negative",
        title="Maximum Element in Array",
        statement="Return the maximum value in an array of N integers.",
        input_format="N followed by N integers.",
        output_format="Single integer maximum.",
        parser_id="int_array",
        validator_id="int_array",
        limits=ResourceLimits(time_ms=1000, memory_mb=256, output_bytes=16384),
    )
    candidate = Submission(
        submission_id="sub_1",
        problem_id="max-element-negative",
        source="#include <iostream>\nint main(){\n  int n, x, ans = 0;\n  for(int i=0;i<n;i++){ if(x>ans) ans=x; }\n}",
    )
    tc = TestCase(
        test_id="t1",
        problem_id="max-element-negative",
        stdin="3\n-5 -2 -9\n",
        strategy_ids=["all_negative"],
        input_validity=InputValidity.VALID,
        generation=GenerationInfo(kind=list(GenerationKind)[0], seed=42),
    )
    fail_verdict = Verdict.COUNTEREXAMPLE_FOUND
    report = ValidationReport(
        report_id="rep_1",
        problem_id="max-element-negative",
        candidate_id="sub_1",
        reference_id="ref_1",
        created_at="2026-12-17T00:00:00Z",
        verdict=fail_verdict,
        provenance=Provenance.DETERMINISTIC,
        executions=[
            ExecutionResult(
                execution_id="ref_1",
                submission_id="ref_1",
                test_id="t1",
                status=ExecutionStatus.COMPLETED,
                stdout="-2\n",
                exit_code=0,
            ),
            ExecutionResult(
                execution_id="cand_1",
                submission_id="sub_1",
                test_id="t1",
                status=ExecutionStatus.COMPLETED,
                stdout="0\n",
                exit_code=0,
            ),
        ],
        counterexamples=[
            Counterexample(
                counterexample_id="ce_1",
                problem_id="max-element-negative",
                candidate_submission_id="sub_1",
                failure_kind=FailureKind.OUTPUT_MISMATCH,
                original_test_id="t1",
                reduced_test=tc,
                reduction=ReductionInfo(status=ReductionStatus.UNCHANGED, attempts=0),
                reference_execution_id="ref_1",
                candidate_execution_id="cand_1",
            )
        ],
    )

    prompt = build_bounded_evidence_prompt(problem=problem, candidate=candidate, report=report, ai_mode="fast")
    assert prompt["authoritative_verdict"] == fail_verdict.value
    assert prompt["expected_output"] == "-2\n"
    assert prompt["actual_output"] == "0\n"

    diag = build_evidence_diagnosis(problem=problem, candidate=candidate, report=report, ai_mode="deep")
    assert diag["verification_status"] == "inferred_from_verified_evidence"
    assert "Line 3" in diag["suspicious_location"]
    assert "O(N)" in diag["time_complexity"]
    assert len(diag["claim_boundaries"]["confirmed_execution_evidence"]) >= 2
    assert len(diag["claim_boundaries"]["inferred_root_cause"]) >= 1

    # Verdict immutability: AI can NEVER override validation engine verdict
    tampered = {**diag, "authoritative_verdict": "no_failure_found"}
    guarded = enforce_verdict_immutability("wrong_answer", tampered)
    assert guarded["authoritative_verdict"] == "wrong_answer"
