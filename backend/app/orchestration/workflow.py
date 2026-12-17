"""Core workflow orchestration: Programmer Mode, Problem Setter Mode, Mistake Memory."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone

from sqlalchemy import desc
from sqlalchemy.orm import Session

from backend.app.adapters.service_adapters import (
    AIServiceAdapter,
    ServiceUnavailableError,
    ValidationEngineAdapter,
)
from backend.app.schemas.contracts import (
    AIAnalysis,
    Explanation,
    ProgressiveHint,
    RevalidateRequest,
    SCHEMA_VERSION,
    TestStrategy,
    TestSuiteEvaluateRequest,
    ValidationReport,
    ValidationSessionRequest,
    Verdict,
    VerificationStatus,
    WorkflowStage,
    WorkflowState,
)
from database.db import DEFAULT_PROFILE_ID
from database.models import (
    AIAnalysisRecord,
    MistakeEntity,
    MutationReportRecord,
    Problem,
    SubmissionRecord,
    TestResultRecord,
    ValidationSession,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


VERIFIED_CANDIDATE_FAILURE_VERDICTS = frozenset(
    {"fail", "runtime_error", "time_limit_exceeded", "timeout", "memory_limit", "output_limit"}
)

VERDICT_PRECEDENCE = {
    Verdict.verified_failure_found.value: 5,
    Verdict.compilation_error.value: 4,
    Verdict.no_failure_found.value: 3,
    Verdict.partially_completed.value: 2,
    Verdict.inconclusive.value: 1,
    Verdict.infrastructure_failure.value: 0,
}


def _compute_integrity_breakdown(report: ValidationReport, *, tests_requested: int | None) -> dict:
    """Compute strict, reconciled per-category integrity counts from execution results.

    Never classifies reference failures or infrastructure errors as verified candidate failures.
    """
    ref_failed = 0
    infra_failed = 0
    budget_exhausted = 0
    verified_candidate_failures = 0

    for r in report.results:
        status_lower = (r.execution_status or "").strip().lower()
        verdict_val = r.verdict.value if hasattr(r.verdict, "value") else str(r.verdict)
        if "reference" in status_lower and ("fail" in status_lower or "error" in status_lower or "timeout" in status_lower):
            ref_failed += 1
        elif "budget" in status_lower or "deadline" in status_lower:
            budget_exhausted += 1
        elif "infra" in status_lower or "sandbox" in status_lower or status_lower == "infrastructure_error":
            infra_failed += 1
        elif verdict_val in VERIFIED_CANDIDATE_FAILURE_VERDICTS:
            verified_candidate_failures += 1

    requested = int(tests_requested) if tests_requested is not None else len(report.results)
    unexecuted = max(0, requested - int(report.tests_executed or 0))
    return {
        "tests_reference_failed": ref_failed,
        "tests_infrastructure_failed": infra_failed,
        "tests_budget_exhausted": budget_exhausted,
        "tests_unexecuted": unexecuted,
        "verified_candidate_failures": verified_candidate_failures,
        "counterexample_verified": verified_candidate_failures > 0,
    }


def _reconcile_verdict(report: ValidationReport, integrity: dict) -> Verdict:
    """Enforce strict aggregate verdict rules:
    - Reference failure alone is NEVER verified_failure_found (must be inconclusive).
    - Budget exhaustion / unexecuted cases without a verified failure is partially_completed.
    - Infrastructure failure never falls through to no_failure_found.
    - Independently verified candidate failure is preserved even when other cases hit infra/ref failure.
    """
    if report.verdict == Verdict.compilation_error:
        return Verdict.compilation_error
    if report.verdict == Verdict.infrastructure_failure and not integrity["counterexample_verified"]:
        return Verdict.infrastructure_failure
    if integrity["counterexample_verified"]:
        return Verdict.verified_failure_found
    if report.verdict == Verdict.verified_failure_found and not integrity["counterexample_verified"]:
        # Guard against reference failure being misclassified as verified candidate failure
        return Verdict.inconclusive
    if integrity["tests_budget_exhausted"] > 0 or (
        integrity["tests_unexecuted"] > 0 and (report.tests_executed or 0) > 0
    ):
        return Verdict.partially_completed
    if integrity["tests_infrastructure_failed"] > 0:
        return (
            Verdict.partially_completed
            if (report.tests_passed or 0) > 0
            else Verdict.infrastructure_failure
        )
    if integrity["tests_reference_failed"] > 0 or (report.tests_inconclusive or 0) > 0:
        return Verdict.inconclusive
    return report.verdict


def _build_default_strategies(problem: Problem, mistake_categories: set[str]) -> list[TestStrategy]:
    strategies: list[TestStrategy] = []
    for idx, raw in enumerate(problem.default_strategies or []):
        prio = raw.get("priority", idx + 1)
        source = "deterministic"
        if raw.get("target_category") in mistake_categories:
            prio = max(0, prio - 1)
            source = "mistake_memory"
        strategies.append(
            TestStrategy(
                strategy_id=raw["strategy_id"],
                name=raw["name"],
                description=raw["description"],
                priority=prio,
                target_category=raw.get("target_category"),
                source=source,
            )
        )
    strategies.sort(key=lambda s: s.priority)
    return strategies


def _deterministic_explanation(problem: Problem, report: ValidationReport) -> Explanation:
    failing = next((r for r in report.results if r.verdict.value in {"fail", "runtime_error", "time_limit_exceeded"}), None)
    raw_hints = problem.hints or [
        "Check the stated constraints against your data types and loop bounds.",
        "Walk through the counterexample step by step.",
        "Revise the faulty assumption and re-run validation.",
    ]
    hints = [
        ProgressiveHint(level=1, title="Conceptual Check", content=raw_hints[0]),
        ProgressiveHint(level=2, title="Target Assumption", content=raw_hints[1] if len(raw_hints) > 1 else raw_hints[0]),
        ProgressiveHint(level=3, title="Reasoning Guidance", content=raw_hints[2] if len(raw_hints) > 2 else raw_hints[-1]),
    ]
    if failing:
        exposing = (
            failing.counterexample.reduced_input
            if failing.counterexample and failing.counterexample.reduction_succeeded
            else failing.input_data
        )
        return Explanation(
            schema_version=SCHEMA_VERSION,
            what_failed=f"Deterministic mismatch ({failing.verdict.value}) detected on strategy '{failing.strategy_id}'.",
            expected_behavior=f"Expected: {failing.expected_output!r}",
            observed_behavior=f"Actual: {failing.actual_output!r}",
            investigation_guidance=(
                "AI explanation service was unavailable. Showing verified deterministic evidence summary directly."
            ),
            progressive_hints=hints,
            exposing_input=exposing,
            inferred_assumption=None,
            suggested_category=problem.category,
            verification_status=VerificationStatus.verified_execution,
            data_source="deterministic_fallback",
            is_simulated=report.is_simulated,
        )
    return Explanation(
        schema_version=SCHEMA_VERSION,
        what_failed="No failure discovered across executed tests.",
        expected_behavior="All executed test cases matched the reference output.",
        observed_behavior=f"{report.tests_passed}/{report.tests_executed} passed.",
        investigation_guidance="Passing a finite test suite does not prove universal correctness.",
        progressive_hints=hints,
        suggested_category=None,
        verification_status=VerificationStatus.verified_execution,
        data_source="deterministic_fallback",
        is_simulated=report.is_simulated,
    )


def _mistake_fingerprint(profile_id: str, problem_id: str, category: str, is_simulated: bool = False) -> str:
    mode = "mock" if is_simulated else "real"
    raw = f"{profile_id}:{problem_id}:{category}:{mode}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def record_mistake_from_session(
    db: Session,
    session: ValidationSession,
    problem: Problem,
    submission_id: str,
    report: ValidationReport,
    explanation: Explanation,
) -> MistakeEntity | None:
    effective_session_verdict = session.verdict or report.verdict.value
    if effective_session_verdict not in {
        Verdict.verified_failure_found.value,
        Verdict.runtime_error.value,
        Verdict.time_limit_exceeded.value,
    }:
        return None
    failing = next(
        (
            r
            for r in report.results
            if r.verdict.value in VERIFIED_CANDIDATE_FAILURE_VERDICTS
            and not (
                "reference" in (r.execution_status or "").lower()
                or "infra" in (r.execution_status or "").lower()
                or "budget" in (r.execution_status or "").lower()
            )
        ),
        None,
    )
    if not failing:
        return None

    inferred_from_verdict = (
        failing.verdict.value
        if failing.verdict.value in {"runtime_error", "time_limit_exceeded"}
        else None
    )
    category = (
        (explanation.suggested_category if explanation else None)
        or inferred_from_verdict
        or problem.category
        or "unclassified_failure"
    )
    fp = _mistake_fingerprint(session.profile_id, problem.problem_id, category, is_simulated=report.is_simulated)
    exposing_input = (
        failing.counterexample.reduced_input
        if failing.counterexample and failing.counterexample.reduction_succeeded
        else failing.input_data
    )

    existing = (
        db.query(MistakeEntity)
        .filter(MistakeEntity.profile_id == session.profile_id, MistakeEntity.fingerprint == fp)
        .first()
    )
    now = _utcnow()
    if existing:
        # Deduplicate repeated processing of the exact same session
        if existing.last_session_id == session.session_id:
            return existing
        existing.recurrence_count += 1
        existing.last_session_id = session.session_id
        existing.last_observed_at = now
        if existing.correction_status == "resolved":
            existing.correction_status = "reoccurred"
        affected = list(existing.affected_problems or [])
        if problem.problem_id not in affected:
            affected.append(problem.problem_id)
            existing.affected_problems = affected
        existing.counterexample_input = exposing_input
        existing.verified_behavior = f"Expected {failing.expected_output!r}, got {failing.actual_output!r}"
        existing.is_simulated = existing.is_simulated or report.is_simulated
        return existing

    entity = MistakeEntity(
        mistake_id=f"mst_{uuid.uuid4().hex[:10]}",
        fingerprint=fp,
        profile_id=session.profile_id,
        category=category,
        problem_id=problem.problem_id,
        submission_id=submission_id,
        session_id=session.session_id,
        last_session_id=session.session_id,
        affected_problems=[problem.problem_id],
        counterexample_input=exposing_input,
        verified_behavior=f"Expected {failing.expected_output!r}, got {failing.actual_output!r}",
        inferred_explanation=(
            (explanation.inferred_assumption or explanation.what_failed)
            if explanation
            else f"Observed verified {failing.verdict.value} on strategy {failing.strategy_id}."
        ),
        hints=[h.content for h in explanation.progressive_hints] if explanation else [],
        classification_status="inferred",
        correction_status="unresolved",
        recurrence_count=1,
        is_simulated=report.is_simulated,
        first_observed_at=now,
        last_observed_at=now,
    )
    db.add(entity)
    return entity


async def run_programmer_validation(
    db: Session,
    problem: Problem,
    req: ValidationSessionRequest | RevalidateRequest,
    ai_adapter: AIServiceAdapter,
    validation_adapter: ValidationEngineAdapter,
    parent_submission_id: str | None = None,
    profile_id: str = DEFAULT_PROFILE_ID,
) -> ValidationSession:
    stages = [
        WorkflowStage(stage="prepare", label="Preparing problem & submission", status="completed"),
        WorkflowStage(stage="analyze", label="Analyzing assumptions (AI)", status="pending"),
        WorkflowStage(stage="validate", label="Running adversarial validation", status="pending"),
        WorkflowStage(stage="explain", label="Preparing evidence explanation", status="pending"),
        WorkflowStage(stage="persist", label="Persisting report & mistake memory", status="pending"),
    ]

    revision_number = 1
    if parent_submission_id:
        parent = db.get(SubmissionRecord, parent_submission_id)
        if parent:
            revision_number = parent.revision_number + 1

    submission = SubmissionRecord(
        submission_id=f"sub_{uuid.uuid4().hex[:10]}",
        problem_id=problem.problem_id,
        profile_id=profile_id,
        parent_submission_id=parent_submission_id,
        revision_number=revision_number,
        language=req.language,
        source_code=req.source_code,
        label=getattr(req, "label", None) or f"Revision {revision_number}",
    )
    db.add(submission)

    session = ValidationSession(
        session_id=f"ses_{uuid.uuid4().hex[:10]}",
        submission_id=submission.submission_id,
        problem_id=problem.problem_id,
        profile_id=profile_id,
        mode="programmer",
        workflow_status=WorkflowState.analyzing.value,
        config={
            "test_count": req.test_count,
            "seed": req.seed,
            "ai_analysis_enabled": req.ai_analysis_enabled,
            "mistake_prioritization_enabled": req.mistake_prioritization_enabled,
            "minimization_enabled": req.minimization_enabled,
        },
        stages=[s.model_dump() for s in stages],
        service_status={},
        started_at=_utcnow(),
    )
    db.add(session)
    # Commit initial session in a short transaction so SQLite's write lock is released
    # before awaiting remote AI and C++ validation HTTP calls.
    db.commit()

    is_real_pipeline = (not ai_adapter.cfg.use_mock_ai) or (not validation_adapter.cfg.use_mock_validation)
    mistake_query = db.query(MistakeEntity).filter(MistakeEntity.profile_id == profile_id)
    if is_real_pipeline:
        # Never feed simulated mock mistakes as historical weaknesses into real AI or real validation.
        mistake_query = mistake_query.filter(MistakeEntity.is_simulated.is_(False))
    mistake_rows = (
        mistake_query.order_by(desc(MistakeEntity.last_observed_at)).limit(20).all()
        if req.mistake_prioritization_enabled
        else []
    )
    mistake_categories = {m.category for m in mistake_rows}
    mistake_context = [
        {"category": m.category, "problem_id": m.problem_id, "recurrence_count": m.recurrence_count}
        for m in mistake_rows
    ]

    # Step 2: Optional AI Analysis (with graceful fallback to deterministic strategies)
    ai_analysis: AIAnalysis | None = None
    ai_status = "skipped"
    strategies = _build_default_strategies(problem, mistake_categories)
    if req.ai_analysis_enabled:
        try:
            ai_analysis = await ai_adapter.analyze_submission(
                problem, req.source_code, mistake_context, profile_id=profile_id
            )
            if ai_analysis.recommended_strategies:
                strategies = ai_analysis.recommended_strategies
            ai_status = "simulated" if ai_analysis.is_simulated else "ok"
            stages[1].status = "completed"
            stages[1].detail = ai_analysis.summary
            db.add(
                AIAnalysisRecord(
                    session_id=session.session_id,
                    analysis_type="assumption_analysis",
                    provider=ai_analysis.provider,
                    model=ai_analysis.model,
                    verification_status=ai_analysis.verification_status.value,
                    is_simulated=ai_analysis.is_simulated,
                    payload=ai_analysis.model_dump(),
                )
            )
        except ServiceUnavailableError as exc:
            ai_status = "unavailable"
            stages[1].status = "skipped"
            stages[1].detail = f"Fallback to deterministic strategies ({exc.structured_error.code})"
    else:
        stages[1].status = "skipped"
        stages[1].detail = "Disabled by user"

    selected = getattr(req, "selected_strategies", None) or []
    if selected:
        filtered = [s for s in strategies if s.strategy_id in selected]
        if filtered:
            strategies = filtered

    # Step 3: Validation Engine Execution
    report = await validation_adapter.validate_solution(
        problem=problem,
        source_code=req.source_code,
        strategies=strategies,
        test_count=req.test_count,
        seed=req.seed,
        minimization_enabled=req.minimization_enabled,
    )
    engine_status = "unavailable" if report.verdict == Verdict.infrastructure_failure else ("simulated" if report.is_simulated else "ok")
    integrity = _compute_integrity_breakdown(
        report,
        tests_requested=report.tests_requested if report.tests_requested is not None else req.test_count,
    )
    effective_verdict = _reconcile_verdict(report, integrity)

    if effective_verdict == Verdict.infrastructure_failure:
        stages[2].status = "failed"
        stages[2].detail = report.error.message if report.error else "Validation engine unreachable"
    elif effective_verdict in {Verdict.inconclusive, Verdict.partially_completed} or integrity["tests_unexecuted"] > 0:
        stages[2].status = "failed" if effective_verdict == Verdict.inconclusive and report.tests_executed == 0 else "partially_completed"
        stages[2].detail = (
            f"{report.tests_passed} passed, {report.tests_failed} verified failed, "
            f"{integrity['tests_reference_failed']} ref failed, "
            f"{integrity['tests_infrastructure_failed']} infra failed, "
            f"{integrity['tests_unexecuted']} unexecuted"
        )
    else:
        stages[2].status = "completed"
        stages[2].detail = f"{report.tests_passed} passed, {report.tests_failed} verified failed ({report.tests_executed} executed)"

    for r in report.results:
        db.add(
            TestResultRecord(
                session_id=session.session_id,
                test_id=r.test_id,
                strategy_id=r.strategy_id,
                input_data=r.input_data,
                expected_output=r.expected_output,
                actual_output=r.actual_output,
                verdict=r.verdict.value,
                execution_status=r.execution_status,
                runtime_ms=r.runtime_ms,
                memory_kb=r.memory_kb,
                diagnostics=r.diagnostics,
                counterexample=r.counterexample.model_dump() if r.counterexample else None,
            )
        )

    # Step 4: Explanation (AI with deterministic fallback)
    explanation: Explanation
    if report.verdict == Verdict.infrastructure_failure:
        explanation = Explanation(
            schema_version=SCHEMA_VERSION,
            what_failed="Validation engine unavailable — no execution was performed.",
            expected_behavior="Expected outputs require isolated execution against the reference solution.",
            observed_behavior="No candidate execution results were produced.",
            investigation_guidance="Check Service Status in Settings and reconnect the validation engine (or enable mock mode for local demos).",
            progressive_hints=[],
            verification_status=VerificationStatus.ai_hypothesis_unverified,
            data_source="system",
            is_simulated=False,
        )
        stages[3].status = "skipped"
        stages[3].detail = "Skipped because validation engine was unavailable"
    elif req.ai_analysis_enabled and ai_status != "unavailable":
        try:
            explanation = await ai_adapter.explain_report(
                problem, req.source_code, report, profile_id=profile_id
            )
            stages[3].status = "completed"
            stages[3].detail = "Prepared explanation & 3-level progressive hints"
        except ServiceUnavailableError:
            explanation = _deterministic_explanation(problem, report)
            stages[3].status = "completed"
            stages[3].detail = "Used deterministic evidence summary (AI explanation unavailable)"
    else:
        explanation = _deterministic_explanation(problem, report)
        stages[3].status = "completed"
        stages[3].detail = "Used deterministic evidence summary"

    # Step 5: Persist session & eligible mistake records
    session.verdict = effective_verdict.value
    session.is_simulated = report.is_simulated
    session.data_source = report.data_source
    session.service_status = {"ai_service": ai_status, "validation_engine": engine_status}
    session.summary_metrics = {
        "tests_requested": report.tests_requested if report.tests_requested is not None else req.test_count,
        "tests_generated": report.tests_generated,
        "tests_executed": report.tests_executed,
        "tests_passed": report.tests_passed,
        "tests_failed": report.tests_failed,
        "tests_inconclusive": report.tests_inconclusive,
        "tests_reference_failed": integrity["tests_reference_failed"],
        "tests_infrastructure_failed": integrity["tests_infrastructure_failed"],
        "tests_budget_exhausted": integrity["tests_budget_exhausted"],
        "tests_unexecuted": integrity["tests_unexecuted"],
        "counterexample_verified": integrity["counterexample_verified"],
        "duration_ms": report.duration_ms,
        "strategies_used": report.strategies_used,
        "seed": report.seed,
        "runtime_info": report.runtime_info,
        "diagnostics": report.diagnostics,
    }
    session.explanation = explanation.model_dump()
    session.error = report.error.model_dump() if report.error else None

    has_incomplete_coverage = (
        integrity["tests_unexecuted"] > 0
        or integrity["tests_budget_exhausted"] > 0
        or integrity["tests_infrastructure_failed"] > 0
        or integrity["tests_reference_failed"] > 0
    )
    if effective_verdict == Verdict.infrastructure_failure:
        session.workflow_status = WorkflowState.partially_completed.value if ai_analysis else WorkflowState.failed.value
    elif (
        report.error is not None
        or effective_verdict in {Verdict.inconclusive, Verdict.partially_completed}
        or has_incomplete_coverage
        or (report.tests_inconclusive > 0 and report.tests_failed == 0)
    ):
        session.workflow_status = WorkflowState.partially_completed.value
    elif ai_status == "unavailable":
        session.workflow_status = WorkflowState.partially_completed.value
    else:
        session.workflow_status = WorkflowState.completed.value

    record_mistake_from_session(db, session, problem, submission.submission_id, report, explanation)
    stages[4].status = "completed"
    stages[4].detail = "Saved to local SQLite database"
    session.stages = [s.model_dump() for s in stages]
    session.completed_at = _utcnow()

    db.commit()
    db.refresh(session)
    return session



async def run_problem_setter_evaluation(
    db: Session,
    problem: Problem,
    req: TestSuiteEvaluateRequest,
    ai_adapter: AIServiceAdapter,
    validation_adapter: ValidationEngineAdapter,
    profile_id: str = DEFAULT_PROFILE_ID,
) -> ValidationSession:
    reference_sol = req.reference_solution or problem.reference_solution
    stages = [
        WorkflowStage(stage="prepare", label="Validating spec & mutant list", status="completed"),
        WorkflowStage(stage="analyze", label="Generating targeted strategies", status="pending"),
        WorkflowStage(stage="validate", label="Evaluating mutants offline", status="pending"),
        WorkflowStage(stage="persist", label="Persisting mutation report", status="pending"),
    ]

    session = ValidationSession(
        session_id=f"ps_{uuid.uuid4().hex[:10]}",
        submission_id=None,
        problem_id=problem.problem_id,
        profile_id=profile_id,
        mode="problem_setter",
        workflow_status=WorkflowState.validating.value,
        config={"test_count": req.test_count, "seed": req.seed, "mutant_count": len(req.mutants)},
        stages=[s.model_dump() for s in stages],
        service_status={},
        started_at=_utcnow(),
    )
    db.add(session)
    # Release SQLite write lock before awaiting remote AI / validation-engine HTTP calls.
    db.commit()

    strategies = _build_default_strategies(problem, set())
    ai_status = "skipped"
    try:
        if req.ai_analysis_enabled:
            try:
                analysis = await ai_adapter.analyze_submission(problem, reference_sol, [])
                if analysis.recommended_strategies:
                    strategies = analysis.recommended_strategies
                ai_status = "simulated" if analysis.is_simulated else "ok"
                stages[1].status = "completed"
                stages[1].detail = f"{len(strategies)} strategy(ies) prepared"
            except ServiceUnavailableError:
                ai_status = "unavailable"
                stages[1].status = "skipped"
                stages[1].detail = "Fallback to deterministic strategies"
        else:
            stages[1].status = "skipped"

        mutation_report = await validation_adapter.evaluate_test_suite(
            problem=problem,
            reference_solution=reference_sol,
            mutants=req.mutants,
            strategies=strategies,
            test_count=req.test_count,
            seed=req.seed,
        )
    except Exception as exc:
        # Never leave a session stuck in 'validating' when a remote call fails or is interrupted.
        stages[2].status = "failed"
        stages[2].detail = str(exc)[:300]
        session.workflow_status = WorkflowState.failed.value
        session.verdict = Verdict.infrastructure_failure.value
        session.error = (
            exc.structured_error.model_dump()
            if isinstance(exc, ServiceUnavailableError)
            else {"code": "EVALUATION_FAILED", "message": "Problem Setter evaluation failed unexpectedly."}
        )
        session.stages = [s.model_dump() for s in stages]
        session.completed_at = _utcnow()
        db.commit()
        raise
    conclusive_mutants = mutation_report.detected_mutants + mutation_report.surviving_mutants
    zero_executable = mutation_report.executable_mutants == 0
    rate_available = (
        mutation_report.mutation_detection_rate_available
        and not zero_executable
        and conclusive_mutants > 0
        and mutation_report.mutation_detection_rate is not None
    )
    is_inconclusive = (
        (not mutation_report.complete)
        or zero_executable
        or (conclusive_mutants == 0)
        or (mutation_report.inconclusive_mutants > 0 and mutation_report.surviving_mutants == 0)
    )

    stages[2].status = "completed" if mutation_report.complete else "failed"
    if rate_available:
        stages[2].detail = (
            f"Detected {mutation_report.detected_mutants}/{conclusive_mutants} conclusive mutants "
            f"({mutation_report.mutation_detection_rate}%)"
            + (f"; {mutation_report.inconclusive_mutants} inconclusive" if mutation_report.inconclusive_mutants else "")
        )
    else:
        stages[2].detail = (
            f"Evaluation inconclusive (complete={mutation_report.complete}, "
            f"inconclusive_mutants={mutation_report.inconclusive_mutants}, conclusive=0)"
        )

    db.add(
        MutationReportRecord(
            session_id=session.session_id,
            total_mutants=mutation_report.total_mutants,
            executable_mutants=mutation_report.executable_mutants,
            compilation_invalid_mutants=mutation_report.compilation_invalid_mutants,
            detected_mutants=mutation_report.detected_mutants,
            surviving_mutants=mutation_report.surviving_mutants,
            inconclusive_mutants=mutation_report.inconclusive_mutants,
            complete=mutation_report.complete,
            mutation_detection_rate_available=rate_available,
            mutation_detection_rate=mutation_report.mutation_detection_rate if rate_available else None,
            tests_generated=mutation_report.tests_generated,
            tests_executed=mutation_report.tests_executed,
            mutants=[m.model_dump() for m in mutation_report.mutants],
            matrix=[row.model_dump() for row in mutation_report.matrix],
            diagnostics=mutation_report.diagnostics,
            is_simulated=mutation_report.is_simulated,
            data_source=mutation_report.data_source,
        )
    )

    stages[3].status = "completed"
    if is_inconclusive:
        session.verdict = Verdict.inconclusive.value
    elif mutation_report.surviving_mutants == 0:
        session.verdict = Verdict.no_failure_found.value
    else:
        session.verdict = Verdict.verified_failure_found.value

    session.workflow_status = (
        WorkflowState.partially_completed.value
        if not mutation_report.complete
        else WorkflowState.completed.value
    )
    session.error = mutation_report.error.model_dump() if mutation_report.error else None
    session.is_simulated = mutation_report.is_simulated
    session.data_source = mutation_report.data_source
    session.service_status = {
        "ai_service": ai_status,
        "validation_engine": "simulated" if mutation_report.is_simulated else "ok",
    }
    session.summary_metrics = {
        "mutation_detection_rate": mutation_report.mutation_detection_rate if rate_available else None,
        "mutation_detection_rate_available": rate_available,
        "complete": mutation_report.complete,
        "inconclusive_mutants": mutation_report.inconclusive_mutants,
        "detected_mutants": mutation_report.detected_mutants,
        "executable_mutants": mutation_report.executable_mutants,
        "surviving_mutants": mutation_report.surviving_mutants,
        "tests_requested": req.test_count,
        "tests_generated": mutation_report.tests_generated,
        "tests_executed": mutation_report.tests_executed,
        "duration_ms": mutation_report.duration_ms,
    }
    session.stages = [s.model_dump() for s in stages]
    session.completed_at = _utcnow()

    db.commit()
    db.refresh(session)
    return session


# ---------------------------------------------------------------------------
# Asynchronous PAYG Product Workflow Preparation & Finalization
# Preserves 100% of AI analysis, formal constraints, verified counterexamples,
# explanations, progressive hints, session history, Mistake Memory & mutation reports.
# ---------------------------------------------------------------------------

async def prepare_programmer_async_job(
    db: Session,
    problem: Problem,
    req: ValidationSessionRequest | RevalidateRequest,
    ai_adapter: AIServiceAdapter,
    *,
    profile_id: str = DEFAULT_PROFILE_ID,
    parent_submission_id: str | None = None,
) -> tuple[ValidationSession, dict]:
    """Create SubmissionRecord + ValidationSession, run AI analysis + Mistake Memory,
    and return `(session, worker_payload)` with the exact engine `/api/v1/validate` payload."""
    stages = [
        WorkflowStage(stage="prepare", label="Preparing problem & submission", status="completed"),
        WorkflowStage(stage="analyze", label="Analyzing assumptions (AI)", status="pending"),
        WorkflowStage(stage="validate", label="Running adversarial validation (async worker)", status="pending"),
        WorkflowStage(stage="explain", label="Preparing evidence explanation", status="pending"),
        WorkflowStage(stage="persist", label="Persisting report & mistake memory", status="pending"),
    ]

    revision_number = 1
    if parent_submission_id:
        parent = db.get(SubmissionRecord, parent_submission_id)
        if parent:
            revision_number = parent.revision_number + 1

    submission = SubmissionRecord(
        submission_id=f"sub_{uuid.uuid4().hex[:10]}",
        problem_id=problem.problem_id,
        profile_id=profile_id,
        parent_submission_id=parent_submission_id,
        revision_number=revision_number,
        language=req.language,
        source_code=req.source_code,
        label=getattr(req, "label", None) or f"Revision {revision_number}",
    )
    db.add(submission)

    session = ValidationSession(
        session_id=f"ses_{uuid.uuid4().hex[:10]}",
        submission_id=submission.submission_id,
        problem_id=problem.problem_id,
        profile_id=profile_id,
        mode="programmer",
        workflow_status=WorkflowState.analyzing.value,
        config={
            "test_count": req.test_count,
            "seed": req.seed,
            "ai_analysis_enabled": req.ai_analysis_enabled,
            "mistake_prioritization_enabled": req.mistake_prioritization_enabled,
            "minimization_enabled": req.minimization_enabled,
            "async_payg": True,
        },
        stages=[s.model_dump() for s in stages],
        service_status={},
        started_at=_utcnow(),
    )
    db.add(session)
    db.commit()

    is_real_pipeline = not ai_adapter.cfg.use_mock_ai
    mistake_query = db.query(MistakeEntity).filter(MistakeEntity.profile_id == profile_id)
    if is_real_pipeline:
        mistake_query = mistake_query.filter(MistakeEntity.is_simulated.is_(False))
    mistake_rows = (
        mistake_query.order_by(desc(MistakeEntity.last_observed_at)).limit(20).all()
        if req.mistake_prioritization_enabled
        else []
    )
    mistake_categories = {m.category for m in mistake_rows}
    mistake_context = [
        {"category": m.category, "problem_id": m.problem_id, "recurrence_count": m.recurrence_count}
        for m in mistake_rows
    ]

    ai_analysis: AIAnalysis | None = None
    ai_status = "skipped"
    strategies = _build_default_strategies(problem, mistake_categories)
    if req.ai_analysis_enabled:
        try:
            ai_analysis = await ai_adapter.analyze_submission(
                problem, req.source_code, mistake_context, profile_id=profile_id
            )
            if ai_analysis.recommended_strategies:
                strategies = ai_analysis.recommended_strategies
            ai_status = "simulated" if ai_analysis.is_simulated else "ok"
            stages[1].status = "completed"
            stages[1].detail = ai_analysis.summary
            db.add(
                AIAnalysisRecord(
                    session_id=session.session_id,
                    analysis_type="assumption_analysis",
                    provider=ai_analysis.provider,
                    model=ai_analysis.model,
                    verification_status=ai_analysis.verification_status.value,
                    is_simulated=ai_analysis.is_simulated,
                    payload=ai_analysis.model_dump(),
                )
            )
        except ServiceUnavailableError as exc:
            ai_status = "unavailable"
            stages[1].status = "skipped"
            stages[1].detail = f"Fallback to deterministic strategies ({exc.structured_error.code})"
    else:
        stages[1].status = "skipped"
        stages[1].detail = "Disabled by user"

    selected = getattr(req, "selected_strategies", None) or []
    if selected:
        filtered = [s for s in strategies if s.strategy_id in selected]
        if filtered:
            strategies = filtered

    session.workflow_status = WorkflowState.validating.value
    session.service_status = {"ai_service": ai_status, "validation_engine": "queued"}
    session.stages = [s.model_dump() for s in stages]
    db.commit()
    db.refresh(session)

    engine_payload = {
        "problem_id": problem.problem_id,
        "formal_schema": problem.formal_schema,
        "constraints": problem.constraints,
        "reference_solution": problem.reference_solution,
        "candidate_solution": req.source_code,
        "strategies": [s.model_dump() for s in strategies],
        "test_count": req.test_count,
        "seed": req.seed,
        "minimization_enabled": req.minimization_enabled,
    }
    worker_payload = {
        "engine_endpoint": "/api/v1/validate",
        "engine_payload": engine_payload,
        "workflow_meta": {
            "session_id": session.session_id,
            "submission_id": submission.submission_id,
            "ai_status": ai_status,
            "ai_analysis_present": ai_analysis is not None,
            "ai_analysis_enabled": req.ai_analysis_enabled,
            "test_count": req.test_count,
            "seed": req.seed,
        },
    }
    return session, worker_payload


async def finalize_programmer_async_job(
    db: Session,
    *,
    session_id: str,
    problem: Problem,
    raw_engine_report: dict | None,
    ai_adapter: AIServiceAdapter,
    workflow_meta: dict,
    engine_error: dict | None = None,
) -> ValidationSession | None:
    """Persist full TestResultRecords, AI/deterministic Explanation + progressive hints,
    ValidationSession metrics/status, and Mistake Memory from a completed worker report."""
    from backend.app.schemas.contracts import StructuredError

    session = db.get(ValidationSession, session_id)
    if session is None:
        return None
    submission = db.get(SubmissionRecord, session.submission_id) if session.submission_id else None
    source_code = submission.source_code if submission else ""
    ai_status = workflow_meta.get("ai_status", "skipped")
    ai_analysis_enabled = bool(workflow_meta.get("ai_analysis_enabled", True))
    ai_analysis_present = bool(workflow_meta.get("ai_analysis_present", False))

    stages = [WorkflowStage.model_validate(s) for s in (session.stages or [])]
    if len(stages) < 5:
        stages = [
            WorkflowStage(stage="prepare", label="Preparing problem & submission", status="completed"),
            WorkflowStage(stage="analyze", label="Analyzing assumptions (AI)", status="completed" if ai_analysis_present else "skipped"),
            WorkflowStage(stage="validate", label="Running adversarial validation", status="pending"),
            WorkflowStage(stage="explain", label="Preparing evidence explanation", status="pending"),
            WorkflowStage(stage="persist", label="Persisting report & mistake memory", status="pending"),
        ]

    if raw_engine_report:
        report = ValidationReport.model_validate(raw_engine_report)
    else:
        err_msg = (engine_error or {}).get("message", "Validation worker failed to produce an execution report.")
        err_code = (engine_error or {}).get("code", "WORKER_EXECUTION_ERROR")
        report = ValidationReport(
            verdict=Verdict.infrastructure_failure,
            tests_requested=int(workflow_meta.get("test_count", 0)),
            tests_generated=0,
            tests_executed=0,
            tests_passed=0,
            tests_failed=0,
            tests_inconclusive=0,
            results=[],
            strategies_used=[],
            seed=int(workflow_meta.get("seed", 42)),
            runtime_info="unavailable",
            diagnostics=err_msg,
            error=StructuredError(code=err_code, message=err_msg, service="validation-engine", retryable=True),
            data_source="real",
            is_simulated=False,
        )

    engine_status = (
        "unavailable"
        if report.verdict == Verdict.infrastructure_failure
        else ("simulated" if report.is_simulated else "ok")
    )
    integrity = _compute_integrity_breakdown(
        report,
        tests_requested=report.tests_requested if report.tests_requested is not None else workflow_meta.get("test_count"),
    )
    effective_verdict = _reconcile_verdict(report, integrity)

    if effective_verdict == Verdict.infrastructure_failure:
        stages[2].status = "failed"
        stages[2].detail = report.error.message if report.error else "Validation engine unreachable"
    elif effective_verdict in {Verdict.inconclusive, Verdict.partially_completed} or integrity["tests_unexecuted"] > 0:
        stages[2].status = "failed" if effective_verdict == Verdict.inconclusive and report.tests_executed == 0 else "partially_completed"
        stages[2].detail = (
            f"{report.tests_passed} passed, {report.tests_failed} verified failed, "
            f"{integrity['tests_reference_failed']} ref failed, "
            f"{integrity['tests_infrastructure_failed']} infra failed, "
            f"{integrity['tests_unexecuted']} unexecuted"
        )
    else:
        stages[2].status = "completed"
        stages[2].detail = f"{report.tests_passed} passed, {report.tests_failed} verified failed ({report.tests_executed} executed)"

    # Idempotent & monotonicity guard: never overwrite an already-completed stronger verdict
    existing_records = (
        db.query(TestResultRecord)
        .filter(TestResultRecord.session_id == session.session_id)
        .all()
    )
    existing_by_test_id = {rec.test_id: rec for rec in existing_records}
    if session.completed_at is not None and session.workflow_status == WorkflowState.completed.value:
        existing_rank = VERDICT_PRECEDENCE.get(session.verdict or "", -1)
        incoming_rank = VERDICT_PRECEDENCE.get(effective_verdict.value, -1)
        if existing_rank >= incoming_rank:
            return session

    # Merge new testcase results without duplicating or overwriting already-conclusive persisted cases
    conclusive_db_verdicts = {"pass", *VERIFIED_CANDIDATE_FAILURE_VERDICTS}
    added_any = False
    for r in report.results:
        prior_rec = existing_by_test_id.get(r.test_id)
        if prior_rec is not None:
            if prior_rec.verdict in conclusive_db_verdicts:
                continue
            # Upgrade previously incomplete/inconclusive record with newly resumed evidence
            prior_rec.expected_output = r.expected_output
            prior_rec.actual_output = r.actual_output
            prior_rec.verdict = r.verdict.value
            prior_rec.execution_status = r.execution_status
            prior_rec.runtime_ms = r.runtime_ms
            prior_rec.memory_kb = r.memory_kb
            prior_rec.diagnostics = r.diagnostics
            prior_rec.counterexample = r.counterexample.model_dump() if r.counterexample else None
            added_any = True
        else:
            rec = TestResultRecord(
                session_id=session.session_id,
                test_id=r.test_id,
                strategy_id=r.strategy_id,
                input_data=r.input_data,
                expected_output=r.expected_output,
                actual_output=r.actual_output,
                verdict=r.verdict.value,
                execution_status=r.execution_status,
                runtime_ms=r.runtime_ms,
                memory_kb=r.memory_kb,
                diagnostics=r.diagnostics,
                counterexample=r.counterexample.model_dump() if r.counterexample else None,
            )
            db.add(rec)
            existing_by_test_id[r.test_id] = rec
            added_any = True

    # If resuming from previously persisted cases, recompute reconciled counts across merged records
    if existing_records and added_any:
        merged_recs = list(existing_by_test_id.values())
        merged_passed = sum(1 for m in merged_recs if m.verdict == "pass")
        merged_ref_failed = sum(
            1
            for m in merged_recs
            if "reference" in (m.execution_status or "").lower()
            and any(tok in (m.execution_status or "").lower() for tok in ("fail", "error", "timeout"))
        )
        merged_budget = sum(
            1
            for m in merged_recs
            if any(tok in (m.execution_status or "").lower() for tok in ("budget", "deadline"))
        )
        merged_infra = sum(
            1
            for m in merged_recs
            if (
                any(tok in (m.execution_status or "").lower() for tok in ("infra", "sandbox"))
                or (m.execution_status or "").strip().lower() == "infrastructure_error"
            )
        )
        merged_verified_failed = sum(
            1
            for m in merged_recs
            if m.verdict in VERIFIED_CANDIDATE_FAILURE_VERDICTS
            and not (
                "reference" in (m.execution_status or "").lower()
                or "infra" in (m.execution_status or "").lower()
                or "budget" in (m.execution_status or "").lower()
            )
        )
        requested_total = int(
            report.tests_requested
            if report.tests_requested is not None
            else (workflow_meta.get("test_count") or len(merged_recs))
        )
        merged_executed = len(merged_recs) - merged_budget
        integrity = {
            "tests_reference_failed": merged_ref_failed,
            "tests_infrastructure_failed": merged_infra,
            "tests_budget_exhausted": merged_budget,
            "tests_unexecuted": max(0, requested_total - merged_executed),
            "verified_candidate_failures": merged_verified_failed,
            "counterexample_verified": merged_verified_failed > 0,
        }
        report.tests_executed = merged_executed
        report.tests_passed = merged_passed
        report.tests_failed = merged_verified_failed
        effective_verdict = _reconcile_verdict(report, integrity)

    # Never downgrade an already-persisted verified_failure_found on stale worker retry
    if (
        session.verdict == Verdict.verified_failure_found.value
        and effective_verdict != Verdict.verified_failure_found
    ):
        return session

    explanation: Explanation
    if report.verdict == Verdict.infrastructure_failure:
        explanation = Explanation(
            schema_version=SCHEMA_VERSION,
            what_failed="Validation worker failed — no verified execution results were produced.",
            expected_behavior="Expected outputs require isolated execution against the reference solution.",
            observed_behavior="No candidate execution results were produced.",
            investigation_guidance="Retry validation once the worker VM is healthy.",
            progressive_hints=[],
            verification_status=VerificationStatus.ai_hypothesis_unverified,
            data_source="system",
            is_simulated=False,
        )
        stages[3].status = "skipped"
        stages[3].detail = "Skipped because validation worker failed"
    elif ai_analysis_enabled and ai_status != "unavailable":
        try:
            explanation = await ai_adapter.explain_report(
                problem, source_code, report, profile_id=session.profile_id
            )
            stages[3].status = "completed"
            stages[3].detail = "Prepared explanation & 3-level progressive hints"
        except ServiceUnavailableError:
            explanation = _deterministic_explanation(problem, report)
            stages[3].status = "completed"
            stages[3].detail = "Used deterministic evidence summary (AI explanation unavailable)"
    else:
        explanation = _deterministic_explanation(problem, report)
        stages[3].status = "completed"
        stages[3].detail = "Used deterministic evidence summary"

    session.verdict = effective_verdict.value
    session.is_simulated = report.is_simulated
    session.data_source = report.data_source
    session.service_status = {"ai_service": ai_status, "validation_engine": engine_status}
    session.summary_metrics = {
        "tests_requested": report.tests_requested if report.tests_requested is not None else workflow_meta.get("test_count"),
        "tests_generated": report.tests_generated,
        "tests_executed": report.tests_executed,
        "tests_passed": report.tests_passed,
        "tests_failed": report.tests_failed,
        "tests_inconclusive": report.tests_inconclusive,
        "tests_reference_failed": integrity["tests_reference_failed"],
        "tests_infrastructure_failed": integrity["tests_infrastructure_failed"],
        "tests_budget_exhausted": integrity["tests_budget_exhausted"],
        "tests_unexecuted": integrity["tests_unexecuted"],
        "counterexample_verified": integrity["counterexample_verified"],
        "duration_ms": report.duration_ms,
        "strategies_used": report.strategies_used,
        "seed": report.seed,
        "runtime_info": report.runtime_info,
        "diagnostics": report.diagnostics,
    }
    session.explanation = explanation.model_dump()
    session.error = report.error.model_dump() if report.error else None

    has_incomplete_coverage = (
        integrity["tests_unexecuted"] > 0
        or integrity["tests_budget_exhausted"] > 0
        or integrity["tests_infrastructure_failed"] > 0
        or integrity["tests_reference_failed"] > 0
    )
    if effective_verdict == Verdict.infrastructure_failure:
        session.workflow_status = WorkflowState.partially_completed.value if ai_analysis_present else WorkflowState.failed.value
    elif (
        report.error is not None
        or effective_verdict in {Verdict.inconclusive, Verdict.partially_completed}
        or has_incomplete_coverage
        or (report.tests_inconclusive > 0 and report.tests_failed == 0)
    ):
        session.workflow_status = WorkflowState.partially_completed.value
    elif ai_status == "unavailable":
        session.workflow_status = WorkflowState.partially_completed.value
    else:
        session.workflow_status = WorkflowState.completed.value

    if session.submission_id and session.completed_at is None:
        record_mistake_from_session(db, session, problem, session.submission_id, report, explanation)
    stages[4].status = "completed"
    stages[4].detail = "Saved report & mistake memory"
    session.stages = [s.model_dump() for s in stages]
    session.completed_at = _utcnow()
    db.commit()
    db.refresh(session)
    return session


async def prepare_problem_setter_async_job(
    db: Session,
    problem: Problem,
    req: TestSuiteEvaluateRequest,
    ai_adapter: AIServiceAdapter,
    *,
    profile_id: str = DEFAULT_PROFILE_ID,
) -> tuple[ValidationSession, dict]:
    """Create Problem Setter ValidationSession, run AI strategy planning, and build
    the exact engine `/api/v1/evaluate-suite` payload for the pull worker."""
    reference_sol = req.reference_solution or problem.reference_solution
    stages = [
        WorkflowStage(stage="prepare", label="Validating spec & mutant list", status="completed"),
        WorkflowStage(stage="analyze", label="Generating targeted strategies", status="pending"),
        WorkflowStage(stage="validate", label="Evaluating mutants offline (async worker)", status="pending"),
        WorkflowStage(stage="persist", label="Persisting mutation report", status="pending"),
    ]

    session = ValidationSession(
        session_id=f"ps_{uuid.uuid4().hex[:10]}",
        submission_id=None,
        problem_id=problem.problem_id,
        profile_id=profile_id,
        mode="problem_setter",
        workflow_status=WorkflowState.validating.value,
        config={"test_count": req.test_count, "seed": req.seed, "mutant_count": len(req.mutants), "async_payg": True},
        stages=[s.model_dump() for s in stages],
        service_status={},
        started_at=_utcnow(),
    )
    db.add(session)
    db.commit()

    strategies = _build_default_strategies(problem, set())
    ai_status = "skipped"
    if req.ai_analysis_enabled:
        try:
            analysis = await ai_adapter.analyze_submission(problem, reference_sol, [], profile_id=profile_id)
            if analysis.recommended_strategies:
                strategies = analysis.recommended_strategies
            ai_status = "simulated" if analysis.is_simulated else "ok"
            stages[1].status = "completed"
            stages[1].detail = f"{len(strategies)} strategy(ies) prepared"
        except ServiceUnavailableError:
            ai_status = "unavailable"
            stages[1].status = "skipped"
            stages[1].detail = "Fallback to deterministic strategies"
    else:
        stages[1].status = "skipped"

    session.service_status = {"ai_service": ai_status, "validation_engine": "queued"}
    session.stages = [s.model_dump() for s in stages]
    db.commit()
    db.refresh(session)

    engine_payload = {
        "problem_id": problem.problem_id,
        "formal_schema": problem.formal_schema,
        "constraints": problem.constraints,
        "reference_solution": reference_sol,
        "mutants": [m.model_dump() for m in req.mutants],
        "strategies": [s.model_dump() for s in strategies],
        "test_count": req.test_count,
        "seed": req.seed,
    }
    worker_payload = {
        "engine_endpoint": "/api/v1/evaluate-suite",
        "engine_payload": engine_payload,
        "workflow_meta": {
            "session_id": session.session_id,
            "ai_status": ai_status,
            "test_count": req.test_count,
            "seed": req.seed,
        },
    }
    return session, worker_payload


async def finalize_problem_setter_async_job(
    db: Session,
    *,
    session_id: str,
    raw_mutation_report: dict | None,
    workflow_meta: dict,
    engine_error: dict | None = None,
) -> ValidationSession | None:
    """Persist full MutationReportRecord and Problem Setter ValidationSession verdict."""
    from backend.app.schemas.contracts import MutationReport

    session = db.get(ValidationSession, session_id)
    if session is None:
        return None
    ai_status = workflow_meta.get("ai_status", "skipped")
    stages = [WorkflowStage.model_validate(s) for s in (session.stages or [])]
    if len(stages) < 4:
        stages = [
            WorkflowStage(stage="prepare", label="Validating spec & mutant list", status="completed"),
            WorkflowStage(stage="analyze", label="Generating targeted strategies", status="completed"),
            WorkflowStage(stage="validate", label="Evaluating mutants offline", status="pending"),
            WorkflowStage(stage="persist", label="Persisting mutation report", status="pending"),
        ]

    if not raw_mutation_report:
        stages[2].status = "failed"
        stages[2].detail = (engine_error or {}).get("message", "Mutation evaluation failed.")[:300]
        session.workflow_status = WorkflowState.failed.value
        session.verdict = Verdict.infrastructure_failure.value
        session.error = engine_error or {"code": "EVALUATION_FAILED", "message": "Problem Setter worker failed."}
        session.service_status = {"ai_service": ai_status, "validation_engine": "unavailable"}
        session.stages = [s.model_dump() for s in stages]
        session.completed_at = _utcnow()
        db.commit()
        db.refresh(session)
        return session

    mutation_report = MutationReport.model_validate(raw_mutation_report)
    conclusive_mutants = mutation_report.detected_mutants + mutation_report.surviving_mutants
    zero_executable = mutation_report.executable_mutants == 0
    rate_available = (
        mutation_report.mutation_detection_rate_available
        and not zero_executable
        and conclusive_mutants > 0
        and mutation_report.mutation_detection_rate is not None
    )
    is_inconclusive = (
        (not mutation_report.complete)
        or zero_executable
        or (conclusive_mutants == 0)
        or (mutation_report.inconclusive_mutants > 0 and mutation_report.surviving_mutants == 0)
    )

    stages[2].status = "completed" if mutation_report.complete else "failed"
    if rate_available:
        stages[2].detail = (
            f"Detected {mutation_report.detected_mutants}/{conclusive_mutants} conclusive mutants "
            f"({mutation_report.mutation_detection_rate}%)"
            + (f"; {mutation_report.inconclusive_mutants} inconclusive" if mutation_report.inconclusive_mutants else "")
        )
    else:
        stages[2].detail = (
            f"Evaluation inconclusive (complete={mutation_report.complete}, "
            f"inconclusive_mutants={mutation_report.inconclusive_mutants}, conclusive=0)"
        )

    existing_mut = db.query(MutationReportRecord).filter(MutationReportRecord.session_id == session.session_id).first()
    if existing_mut is None:
        db.add(
            MutationReportRecord(
                session_id=session.session_id,
                total_mutants=mutation_report.total_mutants,
                executable_mutants=mutation_report.executable_mutants,
                compilation_invalid_mutants=mutation_report.compilation_invalid_mutants,
                detected_mutants=mutation_report.detected_mutants,
                surviving_mutants=mutation_report.surviving_mutants,
                inconclusive_mutants=mutation_report.inconclusive_mutants,
                complete=mutation_report.complete,
                mutation_detection_rate_available=rate_available,
                mutation_detection_rate=mutation_report.mutation_detection_rate if rate_available else None,
                tests_generated=mutation_report.tests_generated,
                tests_executed=mutation_report.tests_executed,
                mutants=[m.model_dump() for m in mutation_report.mutants],
                matrix=[row.model_dump() for row in mutation_report.matrix],
                diagnostics=mutation_report.diagnostics,
                is_simulated=mutation_report.is_simulated,
                data_source=mutation_report.data_source,
            )
        )

    stages[3].status = "completed"
    if is_inconclusive:
        session.verdict = Verdict.inconclusive.value
    elif mutation_report.surviving_mutants == 0:
        session.verdict = Verdict.no_failure_found.value
    else:
        session.verdict = Verdict.verified_failure_found.value

    session.workflow_status = (
        WorkflowState.partially_completed.value if not mutation_report.complete else WorkflowState.completed.value
    )
    session.error = mutation_report.error.model_dump() if mutation_report.error else None
    session.is_simulated = mutation_report.is_simulated
    session.data_source = mutation_report.data_source
    session.service_status = {
        "ai_service": ai_status,
        "validation_engine": "simulated" if mutation_report.is_simulated else "ok",
    }
    session.summary_metrics = {
        "mutation_detection_rate": mutation_report.mutation_detection_rate if rate_available else None,
        "mutation_detection_rate_available": rate_available,
        "complete": mutation_report.complete,
        "inconclusive_mutants": mutation_report.inconclusive_mutants,
        "detected_mutants": mutation_report.detected_mutants,
        "executable_mutants": mutation_report.executable_mutants,
        "surviving_mutants": mutation_report.surviving_mutants,
        "tests_requested": workflow_meta.get("test_count"),
        "tests_generated": mutation_report.tests_generated,
        "tests_executed": mutation_report.tests_executed,
        "duration_ms": mutation_report.duration_ms,
    }
    session.stages = [s.model_dump() for s in stages]
    session.completed_at = _utcnow()
    db.commit()
    db.refresh(session)
    return session
