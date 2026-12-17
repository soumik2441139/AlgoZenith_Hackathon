"""Translate the product's CodeDNA 1.0.0 HTTP contract to the standalone engine."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .inputs import MAX_FIELD_LENGTH, MAX_INTEGER, MIN_INTEGER, SUPPORTED_STRATEGIES, ProblemSpec, TestStrategy
from .models import (
    CaseEvidence, Counterexample, Identifier, Limits, Model, MutationReport, MutationRequest,
    StructuredError, Submission, ValidationReport, ValidationRequest,
)

SCHEMA_VERSION = "1.0.0"
PRODUCT_COUNT_LIMIT = 32
PRODUCT_WALL_SECONDS_ENV = "CODEDNA_PRODUCT_WALL_SECONDS"
ProductInteger = Annotated[int, Field(ge=MIN_INTEGER, le=MAX_INTEGER)]
Source = Annotated[str, Field(min_length=1, max_length=65536)]
StrategyId = Annotated[str, Field(min_length=1, max_length=64)]

PRODUCT_STRATEGY_ALIASES = {
    "all-negative-values": "all_negative",
    "boundary-extrema": "max",
    "single-element": "single",
    "overflow-stress": "overflow",
    "negative-balance": "alternating",
    "unsorted-permutation": "unsorted",
    "self-pair-trap": "duplicates",
    "negative-complements": "alternating",
    "duplicate-cluster": "duplicates",
    "edge-indices": "binary_boundary",
    "zero-duplicate-prefix": "duplicates",
    "prefix-base-case": "binary_boundary",
    "negative-values": "all_negative",
}


class ProductArraySchema(Model):
    type: Literal["int_array", "int_array_with_target", "sorted_int_array_with_target"]
    n_min: Annotated[int, Field(ge=0, le=MAX_FIELD_LENGTH)]
    n_max: Annotated[int, Field(ge=0, le=MAX_INTEGER)]
    val_min: ProductInteger
    val_max: ProductInteger
    target_min: ProductInteger | None = None
    target_max: ProductInteger | None = None

    @model_validator(mode="after")
    def validate_ranges(self) -> ProductArraySchema:
        if self.n_min > self.n_max or self.val_min > self.val_max:
            raise ValueError("array length and element ranges must be ordered")
        if (self.target_min is None) != (self.target_max is None):
            raise ValueError("target_min and target_max must be provided together")
        if self.target_min is not None and self.target_max is not None:
            if self.type == "int_array" or self.target_min > self.target_max:
                raise ValueError("target bounds must be ordered and require a target field")
        return self


class ProductStrategy(Model):
    strategy_id: StrategyId
    name: str = ""
    description: str = ""
    priority: Annotated[int, Field(ge=-1000, le=1000)] = 1
    target_category: str | None = None
    source: str = "deterministic"
    parameters: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_parameters(self) -> ProductStrategy:
        if self.parameters and _canonical_strategy(self.strategy_id) in SUPPORTED_STRATEGIES:
            raise ValueError("supported strategies require empty parameters")
        return self


class ProductRequest(Model):
    schema_version: Literal["1.0.0"] = SCHEMA_VERSION
    problem_id: Identifier
    formal_schema: ProductArraySchema | ProblemSpec
    constraints: list[str] = Field(default_factory=list, max_length=64)
    reference_solution: Source
    strategies: list[ProductStrategy] = Field(default_factory=list, max_length=24)
    test_count: Annotated[int, Field(ge=1, le=PRODUCT_COUNT_LIMIT)]
    seed: Annotated[int, Field(ge=0, le=4294967295)] = 42
    validation_profile: Literal["fast", "thorough"] = "thorough"
    historical_mistake_categories: list[str] = Field(default_factory=list, max_length=16)


class ProductValidationRequest(ProductRequest):
    candidate_solution: Source
    test_count: Annotated[int, Field(ge=1, le=PRODUCT_COUNT_LIMIT)] = 30
    minimization_enabled: bool = True
    async_minimization: bool = False


class ProductMutant(Model):
    mutant_id: Identifier
    name: str
    source_code: Source
    category: str = "unclassified_failure"


class ProductMutationRequest(ProductRequest):
    mutants: list[ProductMutant] = Field(min_length=1, max_length=10)
    test_count: Annotated[int, Field(ge=1, le=PRODUCT_COUNT_LIMIT)] = 25


def to_problem_spec(request: ProductRequest) -> ProblemSpec:
    schema = request.formal_schema
    if isinstance(schema, ProblemSpec):
        if schema.id != request.problem_id:
            raise ValueError("formal_schema.id must match problem_id")
        return schema
    fields: list[dict] = [{
        "kind": "int", "name": "n", "min": schema.n_min, "max": min(schema.n_max, MAX_FIELD_LENGTH),
    }]
    if schema.type != "int_array":
        fields.append({
            "kind": "int", "name": "target",
            "min": schema.val_min if schema.target_min is None else schema.target_min,
            "max": schema.val_max if schema.target_max is None else schema.target_max,
        })
    fields.append({
        "kind": "array", "name": "values", "length_from": "n", "min": schema.val_min, "max": schema.val_max,
        "order": "sorted" if schema.type == "sorted_int_array_with_target" else "any",
    })
    return ProblemSpec.model_validate({"id": request.problem_id, "fields": fields, "group_initial_integers": True})


def _canonical_strategy(strategy_id: str) -> str:
    return PRODUCT_STRATEGY_ALIASES.get(strategy_id, strategy_id)


def _product_strategy_ids(request: ProductRequest) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for strategy in sorted(request.strategies, key=lambda item: item.priority):
        aliases.setdefault(_canonical_strategy(strategy.strategy_id), strategy.strategy_id)
    return aliases


def product_wall_seconds() -> float:
    setting = os.environ.get(PRODUCT_WALL_SECONDS_ENV, "12")
    try:
        wall = float(setting)
    except ValueError:
        raise ValueError(f"{PRODUCT_WALL_SECONDS_ENV} must be a number from 12 to 180") from None
    if not 12 <= wall <= 180:
        raise ValueError(f"{PRODUCT_WALL_SECONDS_ENV} must be a number from 12 to 180")
    return wall


def _compile_timeout_cap_seconds() -> int:
    """Resolve compile timeout ceiling from provider capabilities rather than hardcoded names."""
    selected = os.environ.get("CODEDNA_EXECUTION_PROVIDER", "docker").strip().lower() or "docker"
    try:
        from .providers.registry import build_default_provider_manager

        manager = build_default_provider_manager()
        provider = manager.registry.get(selected)
        # Remote metered cloud providers incur cold-start/image overhead during compile; local Docker does not.
        return 30 if provider.get_capabilities().cost_estimation else 15
    except Exception:
        return 15


def _product_limits(minimization_enabled: bool) -> Limits:
    wall = product_wall_seconds()
    scale = wall / 12
    compile_cap = _compile_timeout_cap_seconds()
    return Limits(
        wall_seconds=wall, compile_seconds=min(compile_cap, 4 * scale), run_seconds=min(4, 1.5 * scale),
        reduction_seconds=min(12, 4 * scale) if minimization_enabled else 0,
        reduction_attempts=min(16, int(12 * scale)) if minimization_enabled else 0,
    )


def _common_request(request: ProductRequest, reference_id: str, minimization_enabled: bool) -> dict:
    return dict(
        problem=to_problem_spec(request), reference=Submission(id=reference_id, source=request.reference_solution),
        strategies=[TestStrategy(id=_canonical_strategy(item.strategy_id), priority=-item.priority)
                    for item in request.strategies],
        seed=request.seed, count=min(request.test_count, PRODUCT_COUNT_LIMIT),
        limits=_product_limits(minimization_enabled),
        validation_profile=request.validation_profile,
        historical_mistake_categories=list(request.historical_mistake_categories),
    )


def to_validation_request(request: ProductValidationRequest) -> ValidationRequest:
    return ValidationRequest(
        **_common_request(request, "reference", request.minimization_enabled and not request.async_minimization),
        candidate=Submission(id="candidate", source=request.candidate_solution),
        async_minimization=request.async_minimization,
    )


def to_mutation_request(request: ProductMutationRequest) -> MutationRequest:
    reserved = {mutant.mutant_id for mutant in request.mutants}
    reference_id = next(name for index in range(len(reserved) + 1)
                        if (name := f"reference-{index}") not in reserved)
    return MutationRequest(
        **_common_request(request, reference_id, False),
        mutants=[Submission(id=mutant.mutant_id, source=mutant.source_code) for mutant in request.mutants],
    )


class ProductError(Model):
    code: str
    message: str
    service: Literal["validation-engine"] = "validation-engine"
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def product_error(code: str, message: str, retryable: bool = False, details: dict | None = None) -> ProductError:
    return ProductError(code=code.upper(), message=message, retryable=retryable, details=details or {})


def _product_error(error: StructuredError | None) -> ProductError | None:
    if error is None:
        return None
    details = {"fields": error.fields} if error.fields else {}
    return product_error(error.code, error.message, error.retryable, details)


class ProductCounterexample(Model):
    original_input: str
    reduced_input: str
    reduction_succeeded: bool
    original_complexity: int
    reduced_complexity: int
    reduction_attempts: int
    budget_exhausted: bool
    complexity_metric_name: Literal["character_length"] = "character_length"


ProductTestVerdict = Literal["pass", "fail", "compilation_error", "runtime_error", "time_limit_exceeded", "inconclusive"]
ProductVerdict = Literal[
    "no_failure_found", "verified_failure_found", "compilation_error", "runtime_error", "time_limit_exceeded",
    "inconclusive", "infrastructure_failure", "partially_completed",
]
_TEST_VERDICT: dict[str, ProductTestVerdict] = {
    "match": "pass", "wrong_answer": "fail", "runtime_error": "runtime_error", "timeout": "time_limit_exceeded",
    "memory_limit": "runtime_error", "output_limit": "runtime_error", "reference_failure": "inconclusive",
    "infrastructure_error": "inconclusive",
}


class ProductExecutionResult(Model):
    test_id: str
    observed_case_id: str
    input_data: str
    verdict: ProductTestVerdict
    strategy_id: str
    execution_status: str
    expected_output: str | None = None
    actual_output: str | None = None
    runtime_ms: float | None = None
    diagnostics: str | None = None
    counterexample: ProductCounterexample | None = None


class ProductReport(Model):
    schema_version: Literal["1.0.0"] = SCHEMA_VERSION
    duration_ms: float | None = None
    diagnostics: str | None = None
    data_source: Literal["real", "mock"] = "real"
    is_simulated: bool = False


class ProductValidationReport(ProductReport):
    verdict: ProductVerdict
    tests_requested: int | None = None
    tests_generated: int | None = None
    tests_executed: int
    tests_passed: int
    tests_failed: int
    tests_inconclusive: int
    results: list[ProductExecutionResult]
    strategies_used: list[str]
    seed: int
    runtime_info: str
    first_failure_ms: float | None = None
    minimization_status: Literal["pending", "running", "completed", "failed", "timed_out", "skipped"] | None = None
    validation_profile: Literal["fast", "thorough"] = "thorough"
    generation_metadata: dict[str, Any] | None = None
    metrics: dict[str, Any] | None = None
    error: ProductError | None = None


def _scope_notes(request: ProductRequest) -> list[str]:
    notes = []
    if request.test_count > PRODUCT_COUNT_LIMIT:
        notes.append(f"The product adapter limits a suite to {PRODUCT_COUNT_LIMIT} generated tests.")
    schema = request.formal_schema
    if isinstance(schema, ProductArraySchema):
        if schema.n_max > MAX_FIELD_LENGTH:
            notes.append(f"This run samples the declared input domain at lengths up to {MAX_FIELD_LENGTH}.")
        if schema.type != "int_array" and schema.target_min is None:
            notes.append("The legacy schema omits target bounds. This run samples targets within the element bounds.")
    return notes


def _counterexample(counter: Counterexample) -> ProductCounterexample:
    original = counter.original.case.stdin
    reduced = counter.reduced.case.stdin
    return ProductCounterexample(
        original_input=original, reduced_input=reduced,
        reduction_succeeded=counter.reduced_complexity < counter.original_complexity,
        original_complexity=len(original), reduced_complexity=len(reduced), reduction_attempts=counter.attempts,
        budget_exhausted=counter.stop_reason in {"attempt_limit", "time_limit"},
    )


def _execution(evidence: CaseEvidence, strategy: str, counter: ProductCounterexample | None) -> ProductExecutionResult:
    candidate = evidence.candidate
    status = "executed" if candidate is not None and candidate.status == "ok" else evidence.outcome
    diagnostics = evidence.description
    execution_error = (candidate.stderr if candidate is not None and candidate.status != "ok"
                       else evidence.reference.stderr if evidence.reference.status != "ok" else "")
    if execution_error:
        diagnostics += f" {execution_error}"
    return ProductExecutionResult(
        test_id=evidence.case.id, observed_case_id=evidence.case.id,
        input_data=evidence.case.stdin, verdict=_TEST_VERDICT[evidence.outcome],
        strategy_id=strategy, execution_status=status, counterexample=counter,
        expected_output=evidence.reference.stdout if evidence.reference.status == "ok" else None,
        actual_output=candidate.stdout if candidate is not None and candidate.status != "infrastructure_error" else None,
        runtime_ms=candidate.duration_ms if candidate is not None and candidate.status != "infrastructure_error" else None,
        diagnostics=diagnostics,
    )


def _validation_verdict(report: ValidationReport) -> ProductVerdict:
    if report.verdict == "verified_failure":
        if any(item.outcome == "wrong_answer" for item in report.cases):
            return "verified_failure_found"
        if any(item.outcome == "timeout" for item in report.cases):
            return "time_limit_exceeded"
        return "runtime_error"
    if report.error is not None:
        if report.error.code == "sandbox_failure" and not any(
            item.outcome != "infrastructure_error" for item in report.cases
        ):
            return "infrastructure_failure"
        if report.error.code == "candidate_compilation_failed" and (
            report.candidate_compile is not None and report.candidate_compile.status == "compile_error"
        ):
            return "compilation_error"
        if report.error.code in {"budget_exhausted", "sandbox_failure"} and report.cases:
            return "partially_completed"
    return "no_failure_found" if report.verdict == "no_failure_found" else "inconclusive"


def product_validation_report(report: ValidationReport, request: ProductValidationRequest) -> ProductValidationReport:
    aliases = _product_strategy_ids(request)
    counter = report.counterexample if request.minimization_enabled else None
    results = []
    for item in report.cases:
        matching_counter = counter if counter is not None and item.case.id == counter.original.case.id else None
        # The product uses the flattened outputs in its explanation of the reduced input.
        observed = matching_counter.reduced if matching_counter else item
        result = _execution(observed, aliases.get(item.case.strategy, item.case.strategy),
                            _counterexample(matching_counter) if matching_counter else None)
        results.append(result.model_copy(update={"test_id": item.case.id}))
    notes = _scope_notes(request) + [warning.message for warning in report.warnings]
    if report.error is not None:
        notes.append(report.error.message)
    verdict = _validation_verdict(report)
    if report.candidate_compile is not None and report.candidate_compile.status != "ok" and report.candidate_compile.stderr:
        notes.append(report.candidate_compile.stderr)
    if verdict == "inconclusive" and report.reference_compile is not None and report.reference_compile.stderr:
        notes.append(report.reference_compile.stderr)
    if counter is not None and counter.stop_reason == "infrastructure_error":
        notes.append("The sandbox failed during reduction. The report includes the last verified input.")
    passed = sum(item.verdict == "pass" for item in results)
    inconclusive = sum(item.verdict == "inconclusive" for item in results)
    is_simulated = report.replay.runner.startswith("simulated")
    return ProductValidationReport(
        verdict=verdict,
        tests_requested=request.test_count,
        tests_generated=report.planned_cases,
        tests_executed=len(results),
        tests_passed=passed,
        tests_failed=len(results) - passed - inconclusive, tests_inconclusive=inconclusive, results=results,
        strategies_used=list(dict.fromkeys(item.strategy_id for item in results)), seed=report.replay.seed,
        runtime_info=report.replay.runner, diagnostics=" ".join(notes) or None, error=_product_error(report.error),
        duration_ms=report.duration_ms, first_failure_ms=report.first_failure_ms,
        minimization_status=report.minimization_status,
        validation_profile=report.validation_profile,
        generation_metadata=report.generation_metadata,
        metrics=report.metrics,
        data_source="mock" if is_simulated else "real", is_simulated=is_simulated,
    )


class ProductMutantSummary(Model):
    mutant_id: str
    name: str
    category: str
    compile_status: Literal["compiled", "compilation_error", "inconclusive", "not_attempted"]
    detected: bool
    detected_by_test_ids: list[str]
    status: Literal["detected", "surviving", "compilation_invalid", "inconclusive"]


MatrixCell = Literal["detected", "no_failure", "inconclusive", "not_executed"]


class ProductMatrixRow(Model):
    test_id: str
    strategy_id: str
    input_preview: str
    cells: dict[str, MatrixCell]


class ProductMutationReport(ProductReport):
    total_mutants: int
    executable_mutants: int
    compilation_invalid_mutants: int
    detected_mutants: int
    surviving_mutants: int
    mutation_detection_rate: float | None
    tests_requested: int | None = None
    tests_generated: int
    tests_executed: int
    mutants: list[ProductMutantSummary]
    matrix: list[ProductMatrixRow]
    complete: bool
    inconclusive_mutants: int
    mutation_detection_rate_available: bool
    validation_profile: Literal["fast", "thorough"] = "thorough"
    generation_metadata: dict[str, Any] | None = None
    metrics: dict[str, Any] | None = None
    error: ProductError | None = None


def _matrix_cell(evidence: CaseEvidence | None) -> MatrixCell:
    if evidence is None:
        return "not_executed"
    verdict = _TEST_VERDICT[evidence.outcome]
    if verdict == "pass":
        return "no_failure"
    if verdict == "inconclusive":
        return "inconclusive"
    return "detected"


def product_mutation_report(report: MutationReport, request: ProductMutationRequest) -> ProductMutationReport:
    submitted = {mutant.mutant_id: mutant for mutant in request.mutants}
    aliases = _product_strategy_ids(request)
    notes = _scope_notes(request) + [warning.message for warning in report.warnings]
    if report.error is not None:
        notes.append(report.error.message)
    if report.inconclusive:
        notes.append(f"{report.inconclusive} mutant evaluations were inconclusive and are marked as 'inconclusive' in the summaries.")
    if report.surviving:
        notes.append(
            f"{report.surviving} mutant(s) survived; surviving mutants may reflect insufficient test coverage or semantically equivalent implementations."
        )
    if report.detection_rate is None:
        notes.append("Mutation detection rate is unavailable because no executable mutant received a definitive result.")
    summaries = []
    states: dict[str, Literal["detected", "surviving", "compilation_invalid", "inconclusive"]] = {
        "detected": "detected",
        "survived": "surviving",
        "compile_invalid": "compilation_invalid",
        "inconclusive": "inconclusive",
    }
    by_mutant = {}
    for mutant in report.mutants:
        by_mutant[mutant.id] = {evidence.case.id: evidence for evidence in mutant.cases}
        metadata = submitted[mutant.id]
        if mutant.compile is None:
            c_status: Literal["compiled", "compilation_error", "inconclusive", "not_attempted"] = "not_attempted"
        elif mutant.compile.status == "ok":
            c_status = "compiled"
        elif mutant.compile.status == "compile_error":
            c_status = "compilation_error"
        else:
            c_status = "inconclusive"
        summaries.append(ProductMutantSummary(
            mutant_id=mutant.id, name=metadata.name, category=metadata.category,
            compile_status=c_status,
            detected=mutant.status == "detected", detected_by_test_ids=mutant.detected_by, status=states[mutant.status],
        ))
    matrix = [ProductMatrixRow(
        test_id=case.id, strategy_id=aliases.get(case.strategy, case.strategy),
        input_preview=case.stdin.strip().replace("\n", " | ")[:120],
        cells={mutant_id: _matrix_cell(cases.get(case.id)) for mutant_id, cases in by_mutant.items()},
    ) for case in report.cases]
    is_simulated = report.replay.runner.startswith("simulated")
    return ProductMutationReport(
        total_mutants=report.supplied, executable_mutants=report.executable,
        compilation_invalid_mutants=report.compile_invalid, detected_mutants=report.detected,
        surviving_mutants=report.surviving,
        mutation_detection_rate=round(100 * report.detection_rate, 2) if report.detection_rate is not None else None,
        tests_requested=request.test_count,
        tests_generated=len(report.cases), tests_executed=len(report.reference_cases), mutants=summaries, matrix=matrix,
        complete=report.complete, inconclusive_mutants=report.inconclusive,
        mutation_detection_rate_available=report.detection_rate is not None,
        validation_profile=report.validation_profile,
        generation_metadata=report.generation_metadata,
        metrics=report.metrics,
        diagnostics=" ".join(notes) or None, error=_product_error(report.error),
        duration_ms=report.duration_ms, data_source="mock" if is_simulated else "real", is_simulated=is_simulated,
    )
