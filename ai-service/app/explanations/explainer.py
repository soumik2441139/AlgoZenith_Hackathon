"""Modules G & H — Evidence-Grounded Explanation and Counterexample Interpretation Engines.

Strictly separates observed deterministic facts from inferred root-cause hypotheses.
Never fabricates execution results, reduction statistics, or mathematical correctness claims.
"""

from __future__ import annotations

from app.explanations.hints import generate_deterministic_hints
from app.schemas import (
    Assumption,
    Counterexample,
    CounterexampleInterpretation,
    ExecutionResult,
    ExecutionStatus,
    Explanation,
    FailureKind,
    InputValidity,
    MistakeCategory,
    ProblemSpec,
    Provenance,
    Submission,
    ValidationReport,
    Verdict,
    VerificationStatus,
)


def _describe_input_properties(stdin: str) -> list[str]:
    """Extract factual, observable properties of the reduced counterexample stdin."""
    props: list[str] = []
    tokens = stdin.strip().split()
    ints: list[int] = []
    for tok in tokens:
        try:
            ints.append(int(tok))
        except ValueError:
            pass

    if not tokens:
        props.append("Empty input text.")
        return props

    props.append(f"Compact input ({len(stdin.splitlines())} line(s), {len(tokens)} token(s)).")
    if len(ints) >= 2:
        n_candidate = ints[0]
        vals = ints[1 : 1 + n_candidate] if 0 < n_candidate <= len(ints) - 1 else ints
        if vals:
            if all(v < 0 for v in vals):
                props.append("All parsed element values are strictly negative.")
            if any(abs(v) >= 1_000_000_000 for v in vals):
                props.append("Contains large-magnitude values near 10^9.")
            if len(vals) == 1:
                props.append("Single-element boundary case.")
            if len(vals) > 1 and len(set(vals)) < len(vals):
                props.append("Contains duplicate element values.")
            if len(vals) > 1 and vals != sorted(vals):
                props.append("Elements are not in ascending sorted order.")
    return props


def _match_assumption(
    ce: Counterexample,
    assumptions: list[Assumption],
    cand_exec: ExecutionResult | None,
    ref_exec: ExecutionResult | None,
) -> tuple[Assumption | None, MistakeCategory]:
    """Link a counterexample to a prior detected assumption or infer a grounded category."""
    if ce.failure_kind == FailureKind.TIME_LIMIT:
        for asm in assumptions:
            if asm.mistake_category == MistakeCategory.TIME_COMPLEXITY:
                return asm, MistakeCategory.TIME_COMPLEXITY
        return None, MistakeCategory.TIME_COMPLEXITY

    if ce.failure_kind == FailureKind.RUNTIME_ERROR:
        matched = next((a for a in assumptions if a.mistake_category == MistakeCategory.MISSING_EDGE_CASE), None)
        return matched, MistakeCategory.MISSING_EDGE_CASE

    # Check strategy IDs on reduced test against assumptions
    strat_ids = set(ce.reduced_test.strategy_ids)
    for asm in assumptions:
        if asm.suggested_strategy_kind in strat_ids or any(
            asm.suggested_strategy_kind.split(".")[-1] in sid for sid in strat_ids
        ):
            return asm, asm.mistake_category

    # Fallback: inspect observed input/output signals and only link an assumption with matching category
    props_text = " ".join(_describe_input_properties(ce.reduced_test.stdin)).lower()
    cand_out = cand_exec.stdout.strip() if cand_exec else ""
    ref_out = ref_exec.stdout.strip() if ref_exec else ""

    inferred_cat: MistakeCategory | None = None
    if "strictly negative" in props_text and cand_out == "0" and ref_out.startswith("-"):
        inferred_cat = MistakeCategory.INCORRECT_INITIALIZATION
    elif "10^9" in props_text and cand_out != ref_out:
        inferred_cat = MistakeCategory.INTEGER_OVERFLOW
    elif "not in ascending sorted order" in props_text:
        inferred_cat = MistakeCategory.MISSING_SORTING_PREREQUISITE
    elif "duplicate" in props_text:
        inferred_cat = MistakeCategory.DUPLICATE_HANDLING

    if inferred_cat is not None:
        matched = next((a for a in assumptions if a.mistake_category == inferred_cat), None)
        return matched, inferred_cat
    if len(assumptions) == 1:
        return assumptions[0], assumptions[0].mistake_category
    return None, MistakeCategory.UNKNOWN


def build_deterministic_explanations(
    problem: ProblemSpec,
    candidate: Submission,
    report: ValidationReport,
    previous_assumptions: list[Assumption] | None = None,
) -> list[Explanation]:
    """Build strictly evidence-grounded explanations from a ValidationReport."""
    assumptions = previous_assumptions or []
    exec_by_id: dict[str, ExecutionResult] = {e.execution_id: e for e in report.executions}
    sim_warning = (
        ["ValidationReport provenance is 'simulated'; evidence was not produced by live execution."]
        if report.provenance == Provenance.SIMULATED
        else []
    )

    # Case 1: Inconclusive report (e.g., reference failed, compile error, or sandbox error)
    if report.verdict == Verdict.INCONCLUSIVE:
        ref_failures = [
            e for e in report.executions
            if e.submission_id == report.reference_id and e.status != ExecutionStatus.COMPLETED
        ]
        cand_compile_errors = [
            e for e in report.executions
            if e.submission_id == report.candidate_id and e.status == ExecutionStatus.COMPILE_ERROR
        ]
        observed_facts = [f"Validation report '{report.report_id}' has verdict 'inconclusive'."]
        if ref_failures:
            observed_facts.append(
                f"Reference execution '{ref_failures[0].execution_id}' failed with status '{ref_failures[0].status.value}'."
            )
            summary = "Validation is inconclusive because the reference solution failed to complete cleanly."
            root_cause = None
        elif cand_compile_errors:
            observed_facts.append(
                f"Candidate submission '{candidate.submission_id}' failed compilation ({cand_compile_errors[0].execution_id})."
            )
            summary = "Candidate submission did not compile; no adversarial execution comparison could be performed."
            root_cause = "Compilation error prevented execution against adversarial inputs."
        else:
            summary = "Validation report is inconclusive; no verified counterexample can be established."
            root_cause = None

        return [
            Explanation(
                explanation_id=f"exp-{report.report_id}-inconclusive",
                report_id=report.report_id,
                counterexample_id=None,
                failure_summary=summary,
                observed_facts=observed_facts,
                observed_behavior=summary,
                expected_behavior="Valid reference execution is required before attributing failure to the candidate.",
                evidence_execution_ids=[e.execution_id for e in report.executions[:5]],
                root_cause_hypothesis=root_cause,
                conceptual_explanation="An inconclusive validation result cannot confirm or refute candidate correctness.",
                uncertainty_notes=sim_warning
                + ["No counterexample was established; inspect engine diagnostics or reference implementation."],
                hints=[],
                suggested_mistake_category=MistakeCategory.UNKNOWN,
                classification_status=VerificationStatus.UNVERIFIED_EXPLANATION,
                origin="deterministic",
            )
        ]

    # Case 2: No failure observed — NEVER claim mathematical correctness or invent a failure
    if report.verdict == Verdict.NO_FAILURE_OBSERVED:
        observed_facts = [
            f"Validation report '{report.report_id}' completed with verdict 'no_failure_observed'.",
            f"Total test cases recorded: {len(report.tests)}.",
            f"Total comparisons recorded: {len(report.comparisons)}.",
        ]
        return [
            Explanation(
                explanation_id=f"exp-{report.report_id}-no-failure",
                report_id=report.report_id,
                counterexample_id=None,
                failure_summary="No failure was observed on the tested inputs.",
                observed_facts=observed_facts,
                observed_behavior="Candidate matched the reference on all executed valid test cases in this run.",
                expected_behavior="Matches reference output within configured resource limits.",
                evidence_execution_ids=[e.execution_id for e in report.executions[:6]],
                root_cause_hypothesis=None,
                conceptual_explanation=(
                    "Passing a finite set of adversarial tests increases confidence but does NOT prove "
                    "mathematical correctness for all valid inputs."
                ),
                uncertainty_notes=sim_warning
                + ["Finite testing cannot guarantee absence of untested edge cases."],
                hints=[],
                suggested_mistake_category=MistakeCategory.UNKNOWN,
                classification_status=VerificationStatus.UNVERIFIED_EXPLANATION,
                origin="deterministic",
            )
        ]

    # Guard: verdict claims counterexample_found, but counterexamples list is empty
    if not report.counterexamples:
        return [
            Explanation(
                explanation_id=f"exp-{report.report_id}-missing-ce",
                report_id=report.report_id,
                counterexample_id=None,
                failure_summary="Validation report reported counterexample_found without counterexample evidence; treating as inconclusive.",
                observed_facts=[
                    f"Validation report '{report.report_id}' has verdict '{report.verdict.value}' with 0 counterexample records."
                ],
                observed_behavior="No counterexample evidence payload was supplied.",
                expected_behavior="At least one valid counterexample with candidate and reference executions is required.",
                evidence_execution_ids=[e.execution_id for e in report.executions[:5]],
                root_cause_hypothesis=None,
                conceptual_explanation="Cannot infer a root cause without concrete counterexample evidence.",
                uncertainty_notes=sim_warning + ["Incomplete ValidationReport; no failure cause inferred."],
                hints=[],
                suggested_mistake_category=MistakeCategory.UNKNOWN,
                classification_status=VerificationStatus.UNVERIFIED_EXPLANATION,
                origin="deterministic",
            )
        ]

    # Case 3: One or more counterexamples discovered
    explanations: list[Explanation] = []
    for ce in report.counterexamples:
        cand_exec = exec_by_id.get(ce.candidate_execution_id)
        ref_exec = exec_by_id.get(ce.reference_execution_id)

        # Invariant: only valid inputs with completed reference execution & non-sandbox/compile candidate execution establish counterexamples
        invalid_reason: str | None = None
        if ce.reduced_test.input_validity != InputValidity.VALID:
            invalid_reason = f"Reduced test input validity is '{ce.reduced_test.input_validity.value}' (must be 'valid')."
        elif ref_exec is None:
            invalid_reason = f"Referenced reference execution '{ce.reference_execution_id}' is missing from report.executions."
        elif ref_exec.status != ExecutionStatus.COMPLETED:
            invalid_reason = f"Reference execution '{ref_exec.execution_id}' ended with status '{ref_exec.status.value}'."
        elif cand_exec is None:
            invalid_reason = f"Referenced candidate execution '{ce.candidate_execution_id}' is missing from report.executions."
        elif cand_exec.status in {ExecutionStatus.SANDBOX_ERROR, ExecutionStatus.COMPILE_ERROR}:
            invalid_reason = f"Candidate execution '{cand_exec.execution_id}' ended with '{cand_exec.status.value}', not a verified runtime/output counterexample."

        if invalid_reason is not None:
            explanations.append(
                Explanation(
                    explanation_id=f"exp-{ce.counterexample_id}",
                    report_id=report.report_id,
                    counterexample_id=ce.counterexample_id,
                    failure_summary=f"Counterexample '{ce.counterexample_id}' is inconclusive: {invalid_reason}",
                    observed_facts=[invalid_reason],
                    observed_behavior=invalid_reason,
                    expected_behavior="Valid input with completed reference execution is required to establish a counterexample.",
                    evidence_execution_ids=[ce.candidate_execution_id, ce.reference_execution_id],
                    root_cause_hypothesis=None,
                    conceptual_explanation="Cannot attribute failure to candidate logic without valid input and completed reference execution.",
                    uncertainty_notes=sim_warning + [invalid_reason],
                    hints=[],
                    suggested_mistake_category=MistakeCategory.UNKNOWN,
                    classification_status=VerificationStatus.UNVERIFIED_EXPLANATION,
                    origin="deterministic",
                )
            )
            continue

        matched_asm, category = _match_assumption(ce, assumptions, cand_exec, ref_exec)
        cand_stdout = cand_exec.stdout.strip() if cand_exec else "<not supplied>"
        ref_stdout = ref_exec.stdout.strip() if ref_exec else "<not supplied>"
        cand_status = cand_exec.status.value if cand_exec else "unknown"
        ref_status = ref_exec.status.value if ref_exec else "unknown"

        observed_facts = [
            f"Counterexample '{ce.counterexample_id}' recorded failure kind '{ce.failure_kind.value}'.",
            f"Reduced input validity: '{ce.reduced_test.input_validity.value}'.",
            f"Candidate execution '{ce.candidate_execution_id}' status: '{cand_status}', stdout: '{cand_stdout[:120]}'.",
            f"Reference execution '{ce.reference_execution_id}' status: '{ref_status}', stdout: '{ref_stdout[:120]}'.",
            f"Reduction status reported by engine: '{ce.reduction.status.value}' (attempts={ce.reduction.attempts}, minimality={ce.reduction.minimality}).",
        ]
        if cand_exec and cand_exec.duration_ms is not None:
            observed_facts.append(f"Candidate reported duration: {cand_exec.duration_ms} ms.")

        behavior_diff = (
            f"Candidate returned '{cand_stdout[:100]}' (status={cand_status}) whereas reference returned '{ref_stdout[:100]}'."
            if ce.failure_kind == FailureKind.OUTPUT_MISMATCH
            else f"Candidate failed with '{ce.failure_kind.value}' (status={cand_status}) while reference completed with '{ref_stdout[:100]}'."
        )

        # Module H — Counterexample Interpretation
        input_props = _describe_input_properties(ce.reduced_test.stdin)
        interpretation = CounterexampleInterpretation(
            counterexample_id=ce.counterexample_id,
            reduction_status=ce.reduction.status,
            reduction_attempts=ce.reduction.attempts,
            minimality_note="Global minimality is not proven; reduction reflects the bounded result reported by the validation engine.",
            key_input_properties=input_props,
            preserved_failure_kind=ce.failure_kind,
            targeted_assumption_id=matched_asm.assumption_id if matched_asm else None,
            why_easier_to_reason=(
                "A smaller input isolates the exact triggering condition with fewer loop iterations to trace by hand."
                if ce.reduction.status.value == "reduced"
                else "This counterexample directly exhibits the failing condition without extra test orchestration."
            ),
            behavior_difference=behavior_diff,
        )

        # Inferred root cause (explicitly separated from observed facts)
        if matched_asm is not None:
            root_cause = (
                f"Inferred root cause (linked to {matched_asm.assumption_id}): {matched_asm.why_invalid}"
            )
        elif category == MistakeCategory.INCORRECT_INITIALIZATION:
            root_cause = "Inferred root cause: the answer accumulator may be initialized to 0 instead of an element from the input or numeric minimum."
        elif category == MistakeCategory.INTEGER_OVERFLOW:
            root_cause = "Inferred root cause: an intermediate sum or product may have exceeded 32-bit signed integer capacity."
        elif category == MistakeCategory.MISSING_SORTING_PREREQUISITE:
            root_cause = "Inferred root cause: the candidate appears to rely on sorted order that is not guaranteed by the problem constraints."
        elif category == MistakeCategory.BINARY_SEARCH_BOUNDARY:
            root_cause = "Inferred root cause: binary search loop condition or boundary update appears to skip an edge index."
        elif category == MistakeCategory.DUPLICATE_HANDLING:
            root_cause = "Inferred root cause: repeated values appear to be collapsed or miscounted."
        elif ce.failure_kind == FailureKind.TIME_LIMIT:
            root_cause = "Inferred root cause: candidate time complexity exceeds the configured limit for large valid inputs."
        else:
            root_cause = "Inferred root cause: candidate logic diverges from the reference specification on the observed input."

        hints = generate_deterministic_hints(
            category=category,
            failure_kind=ce.failure_kind,
            reduced_stdin=ce.reduced_test.stdin,
            expected_stdout=ref_stdout,
            actual_stdout=cand_stdout,
        )

        uncertainty = list(sim_warning)
        uncertainty.append(
            "Observed outputs are verified facts from the validation report; the root-cause diagnosis is an inference."
        )

        explanations.append(
            Explanation(
                explanation_id=f"exp-{ce.counterexample_id}",
                report_id=report.report_id,
                counterexample_id=ce.counterexample_id,
                failure_summary=f"Candidate failed with {ce.failure_kind.value} on counterexample '{ce.counterexample_id}'.",
                observed_facts=observed_facts,
                observed_behavior=f"Candidate status={cand_status}, stdout='{cand_stdout[:120]}'",
                expected_behavior=f"Reference status={ref_status}, stdout='{ref_stdout[:120]}'",
                evidence_execution_ids=[ce.candidate_execution_id, ce.reference_execution_id],
                root_cause_hypothesis=root_cause,
                relevant_assumption_id=matched_asm.assumption_id if matched_asm else None,
                conceptual_explanation=(
                    f"This counterexample demonstrates a concrete valid input for '{problem.title}' where "
                    f"the candidate's behavior diverges from the reference."
                ),
                uncertainty_notes=uncertainty,
                counterexample_interpretation=interpretation,
                hints=hints,
                suggested_mistake_category=category,
                classification_status=VerificationStatus.INFERRED_ROOT_CAUSE,
                origin="deterministic",
            )
        )

    return explanations
