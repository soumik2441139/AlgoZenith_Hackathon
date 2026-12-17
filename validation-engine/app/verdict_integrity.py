"""Strict validation result classification, aggregate verdicts, and partial-execution recovery.

Prevents the two critical verdict bugs:
  1. Never classifies a REFERENCE_FAILURE or INFRASTRUCTURE_FAILURE as a verified candidate failure.
  2. Never reports VERIFIED_CORRECT when budget exhausted or testcases remain unexecuted.
  3. Preserves independently verified counterexamples even when another testcase hits infrastructure failure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class CaseOutcomeV2(str, Enum):
    PASS = "PASS"
    CANDIDATE_FAILURE = "CANDIDATE_FAILURE"
    REFERENCE_FAILURE = "REFERENCE_FAILURE"
    CANDIDATE_TIMEOUT = "CANDIDATE_TIMEOUT"
    REFERENCE_TIMEOUT = "REFERENCE_TIMEOUT"
    COMPILATION_FAILURE = "COMPILATION_FAILURE"
    INFRASTRUCTURE_FAILURE = "INFRASTRUCTURE_FAILURE"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    NOT_EXECUTED = "NOT_EXECUTED"
    INCONCLUSIVE = "INCONCLUSIVE"


class AggregateVerdictV2(str, Enum):
    VERIFIED_CORRECT = "VERIFIED_CORRECT"
    VERIFIED_FAILURE_FOUND = "VERIFIED_FAILURE_FOUND"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    INFRASTRUCTURE_FAILURE = "INFRASTRUCTURE_FAILURE"
    COMPILATION_FAILURE = "COMPILATION_FAILURE"
    INCONCLUSIVE = "INCONCLUSIVE"


VERIFIED_CANDIDATE_FAILURE_OUTCOMES: frozenset[CaseOutcomeV2] = frozenset(
    {CaseOutcomeV2.CANDIDATE_FAILURE, CaseOutcomeV2.CANDIDATE_TIMEOUT}
)
REFERENCE_PROBLEM_OUTCOMES: frozenset[CaseOutcomeV2] = frozenset(
    {CaseOutcomeV2.REFERENCE_FAILURE, CaseOutcomeV2.REFERENCE_TIMEOUT}
)


def classify_case_outcome(
    *,
    reference_status: str | None,
    candidate_status: str | None,
    outputs_match: bool | None,
    budget_exhausted: bool = False,
) -> CaseOutcomeV2:
    """Strictly classify a single differential testcase outcome."""
    if budget_exhausted:
        return CaseOutcomeV2.BUDGET_EXHAUSTED
    if reference_status is None:
        return CaseOutcomeV2.NOT_EXECUTED
    if reference_status == "infrastructure_error":
        return CaseOutcomeV2.INFRASTRUCTURE_FAILURE
    if reference_status == "timeout":
        return CaseOutcomeV2.REFERENCE_TIMEOUT
    if reference_status != "ok":
        return CaseOutcomeV2.REFERENCE_FAILURE

    # Reference succeeded — now inspect candidate
    if candidate_status is None:
        return CaseOutcomeV2.NOT_EXECUTED
    if candidate_status == "infrastructure_error":
        return CaseOutcomeV2.INFRASTRUCTURE_FAILURE
    if candidate_status == "compile_error":
        return CaseOutcomeV2.COMPILATION_FAILURE
    if candidate_status == "timeout":
        return CaseOutcomeV2.CANDIDATE_TIMEOUT
    if candidate_status != "ok":
        return CaseOutcomeV2.CANDIDATE_FAILURE
    if outputs_match is True:
        return CaseOutcomeV2.PASS
    if outputs_match is False:
        return CaseOutcomeV2.CANDIDATE_FAILURE
    return CaseOutcomeV2.INCONCLUSIVE


@dataclass(frozen=True)
class AggregatedValidationSummary:
    verdict: AggregateVerdictV2
    complete: bool
    planned_tests: int
    executed_tests: int
    passed_tests: int
    verified_failed_tests: int
    reference_failures: int
    infrastructure_failures: int
    budget_exhausted_tests: int
    unexecuted_tests: int
    inconclusive_tests: int
    has_verified_counterexample: bool
    unfinished_case_ids: list[str] = field(default_factory=list)


def aggregate_validation_verdict(
    *,
    planned_case_ids: list[str],
    outcomes_by_case: dict[str, CaseOutcomeV2],
    reference_compile_status: str = "ok",
    candidate_compile_status: str = "ok",
    workflow_budget_exhausted: bool = False,
) -> AggregatedValidationSummary:
    """Compute strict, honest aggregate verdict and reconciled per-category counts."""
    planned = len(planned_case_ids)

    if reference_compile_status == "infrastructure_error":
        return AggregatedValidationSummary(
            verdict=AggregateVerdictV2.INFRASTRUCTURE_FAILURE,
            complete=False,
            planned_tests=planned,
            executed_tests=0,
            passed_tests=0,
            verified_failed_tests=0,
            reference_failures=0,
            infrastructure_failures=planned,
            budget_exhausted_tests=0,
            unexecuted_tests=planned,
            inconclusive_tests=0,
            has_verified_counterexample=False,
            unfinished_case_ids=list(planned_case_ids),
        )
    if reference_compile_status != "ok":
        return AggregatedValidationSummary(
            verdict=AggregateVerdictV2.INCONCLUSIVE,
            complete=False,
            planned_tests=planned,
            executed_tests=0,
            passed_tests=0,
            verified_failed_tests=0,
            reference_failures=planned,
            infrastructure_failures=0,
            budget_exhausted_tests=0,
            unexecuted_tests=planned,
            inconclusive_tests=planned,
            has_verified_counterexample=False,
            unfinished_case_ids=list(planned_case_ids),
        )
    if candidate_compile_status == "compile_error":
        return AggregatedValidationSummary(
            verdict=AggregateVerdictV2.COMPILATION_FAILURE,
            complete=True,
            planned_tests=planned,
            executed_tests=0,
            passed_tests=0,
            verified_failed_tests=0,
            reference_failures=0,
            infrastructure_failures=0,
            budget_exhausted_tests=0,
            unexecuted_tests=planned,
            inconclusive_tests=0,
            has_verified_counterexample=False,
            unfinished_case_ids=[],
        )
    if candidate_compile_status == "infrastructure_error":
        return AggregatedValidationSummary(
            verdict=AggregateVerdictV2.INFRASTRUCTURE_FAILURE,
            complete=False,
            planned_tests=planned,
            executed_tests=0,
            passed_tests=0,
            verified_failed_tests=0,
            reference_failures=0,
            infrastructure_failures=planned,
            budget_exhausted_tests=0,
            unexecuted_tests=planned,
            inconclusive_tests=0,
            has_verified_counterexample=False,
            unfinished_case_ids=list(planned_case_ids),
        )

    passed = 0
    verified_failed = 0
    ref_failed = 0
    infra_failed = 0
    budget_hit = 0
    unexecuted = 0
    inconclusive = 0
    unfinished: list[str] = []

    for cid in planned_case_ids:
        oc = outcomes_by_case.get(cid, CaseOutcomeV2.NOT_EXECUTED)
        if oc == CaseOutcomeV2.PASS:
            passed += 1
        elif oc in VERIFIED_CANDIDATE_FAILURE_OUTCOMES:
            verified_failed += 1
        elif oc in REFERENCE_PROBLEM_OUTCOMES:
            ref_failed += 1
            inconclusive += 1
        elif oc == CaseOutcomeV2.INFRASTRUCTURE_FAILURE:
            infra_failed += 1
            unfinished.append(cid)
        elif oc == CaseOutcomeV2.BUDGET_EXHAUSTED:
            budget_hit += 1
            unfinished.append(cid)
        elif oc == CaseOutcomeV2.NOT_EXECUTED:
            unexecuted += 1
            unfinished.append(cid)
        else:
            inconclusive += 1

    executed = planned - unexecuted - budget_hit
    has_verified_ce = verified_failed > 0
    complete = (unexecuted == 0 and budget_hit == 0 and infra_failed == 0 and ref_failed == 0 and not workflow_budget_exhausted)

    if has_verified_ce:
        verdict = AggregateVerdictV2.VERIFIED_FAILURE_FOUND
    elif workflow_budget_exhausted or budget_hit > 0 or (unexecuted > 0 and executed > 0):
        verdict = AggregateVerdictV2.PARTIALLY_COMPLETED
    elif infra_failed > 0:
        verdict = AggregateVerdictV2.INFRASTRUCTURE_FAILURE
    elif ref_failed > 0 or inconclusive > 0:
        verdict = AggregateVerdictV2.INCONCLUSIVE
    elif complete and passed == planned and planned > 0:
        verdict = AggregateVerdictV2.VERIFIED_CORRECT
    else:
        verdict = AggregateVerdictV2.INCONCLUSIVE

    return AggregatedValidationSummary(
        verdict=verdict,
        complete=complete,
        planned_tests=planned,
        executed_tests=executed,
        passed_tests=passed,
        verified_failed_tests=verified_failed,
        reference_failures=ref_failed,
        infrastructure_failures=infra_failed,
        budget_exhausted_tests=budget_hit,
        unexecuted_tests=unexecuted,
        inconclusive_tests=inconclusive,
        has_verified_counterexample=has_verified_ce,
        unfinished_case_ids=unfinished,
    )


CONCLUSIVE_OUTCOMES: frozenset[CaseOutcomeV2] = frozenset(
    {
        CaseOutcomeV2.PASS,
        CaseOutcomeV2.CANDIDATE_FAILURE,
        CaseOutcomeV2.CANDIDATE_TIMEOUT,
        CaseOutcomeV2.COMPILATION_FAILURE,
    }
)


@dataclass(frozen=True)
class CaseExecutionTelemetry:
    """Independent reference & candidate execution evidence for a single testcase."""

    case_id: str
    reference_compile_status: str = "ok"
    candidate_compile_status: str = "ok"
    reference_status: str | None = None
    candidate_status: str | None = None
    reference_exit_code: int | None = None
    candidate_exit_code: int | None = None
    reference_runtime_ms: float | None = None
    candidate_runtime_ms: float | None = None
    provider_startup_ms: float | None = None
    reference_timed_out: bool = False
    candidate_timed_out: bool = False
    reference_output_truncated: bool = False
    candidate_output_truncated: bool = False
    cleanup_succeeded: bool = True
    outcome: CaseOutcomeV2 = CaseOutcomeV2.NOT_EXECUTED


@dataclass
class ProgressiveExecutionCheckpoint:
    """Durable checkpoint enabling safe resumption of unfinished testcases without duplication."""

    job_id: str
    planned_case_ids: list[str]
    completed_outcomes: dict[str, CaseOutcomeV2] = field(default_factory=dict)
    preserved_counterexample_ids: list[str] = field(default_factory=list)
    wall_time_budget_seconds: float = 120.0
    elapsed_seconds: float = 0.0
    resumed_count: int = 0

    def remaining_budget_seconds(self) -> float:
        return max(0.0, self.wall_time_budget_seconds - self.elapsed_seconds)

    def unfinished_case_ids(self) -> list[str]:
        return select_resumable_cases(
            planned_case_ids=self.planned_case_ids,
            outcomes_by_case=self.completed_outcomes,
        )


def should_admit_next_case(
    *,
    remaining_budget_seconds: float,
    estimated_case_seconds: float = 4.0,
    safety_margin_seconds: float = 5.0,
) -> bool:
    """Return False when remaining workflow wall-time budget is insufficient to safely run another case."""
    return remaining_budget_seconds >= (estimated_case_seconds + safety_margin_seconds)


def merge_resumed_results(
    existing_outcomes: dict[str, CaseOutcomeV2],
    resumed_outcomes: dict[str, CaseOutcomeV2],
) -> dict[str, CaseOutcomeV2]:
    """Idempotently merge resumed execution outcomes without duplicating or overwriting conclusive results."""
    merged = dict(existing_outcomes)
    for cid, outcome in resumed_outcomes.items():
        prior = merged.get(cid)
        if prior in CONCLUSIVE_OUTCOMES:
            # Never overwrite an already-conclusive result or verified counterexample
            continue
        merged[cid] = outcome
    return merged


def select_resumable_cases(
    planned_case_ids: list[str],
    completed_case_ids: set[str] | None = None,
    *,
    outcomes_by_case: dict[str, CaseOutcomeV2] | None = None,
) -> list[str]:
    """Return ONLY unfinished testcase IDs so partial resumption never duplicates completed cases."""
    if outcomes_by_case is not None:
        return [
            cid
            for cid in planned_case_ids
            if outcomes_by_case.get(cid) not in CONCLUSIVE_OUTCOMES
        ]
    done = completed_case_ids or set()
    return [cid for cid in planned_case_ids if cid not in done]
