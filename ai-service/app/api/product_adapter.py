"""Thin Product Compatibility Adapter for Sagnik's Backend and Raunak's Validation Engine.

Exposes:
  - POST /api/v1/analyze  (returns Sagnik's AIAnalysis v1.0.0 schema)
  - POST /api/v1/explain  (returns Sagnik's Explanation v1.0.0 schema)

Maps internal canonical strategies and mistake categories to the exact product-facing
strategy IDs supported by Raunak's validation-engine (`STRATEGIES.md`) and Sagnik's
`backend/app/schemas/contracts.py` without modifying standalone `/v1/*` routes.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.explanations import generate_deterministic_hints
from app.intelligence import IntelligencePipeline
from app.schemas import (
    AnalysisSource,
    AnalyzeRequest,
    Counterexample,
    ExecutionResult,
    ExecutionStatus,
    ExplainRequest,
    FailureKind,
    GenerationInfo,
    GenerationKind,
    InputValidity,
    MistakeCategory,
    MistakeRecord,
    MistakeStatus,
    ProblemSpec,
    Provenance,
    ReductionInfo,
    ReductionStatus,
    ResourceLimits,
    Submission,
    TestCase,
    ValidationReport,
    Verdict,
    VerificationStatus,
    utc_now_iso,
)

product_router = APIRouter(prefix="/api/v1", tags=["product-compatibility"])

PRODUCT_SCHEMA_VERSION = "1.0.0"

# Canonical ai-service strategy kind -> (Raunak/Sagnik product strategy_id, display name, description)
KIND_TO_PRODUCT_STRATEGY: dict[str, tuple[str, str, str]] = {
    "array.negative_only": (
        "all-negative-values",
        "All-Negative Domain",
        "Generate strictly negative arrays to expose zero-initialization assumptions.",
    ),
    "array.overflow_sum": (
        "overflow-stress",
        "64-bit Overflow Stress",
        "Generate large-magnitude arrays whose aggregate exceeds 32-bit signed int bounds.",
    ),
    "array.extreme_values": (
        "boundary-extrema",
        "Boundary Extrema",
        "Test maximum and minimum permitted domain values.",
    ),
    "array.min_size": (
        "single-element",
        "Single Element Boundary",
        "Test minimum permitted array length (e.g., n = 1).",
    ),
    "array.unsorted": (
        "unsorted-permutation",
        "Unsorted Permutation",
        "Generate unsorted arrays with inversions to expose missing sorting prerequisites.",
    ),
    "array.decreasing": (
        "unsorted-permutation",
        "Unsorted / Reverse Order",
        "Generate descending arrays to expose ascending-order assumptions.",
    ),
    "array.duplicate_heavy": (
        "duplicate-cluster",
        "Duplicate Value Cluster",
        "Generate repeated elements to expose uniqueness assumptions and tie-breaking bugs.",
    ),
    "array.all_equal": (
        "duplicate-cluster",
        "All-Equal Elements",
        "Generate identical elements to test strict-inequality and duplicate handling.",
    ),
    "array.alternating_high_low": (
        "negative-balance",
        "Alternating High/Low Values",
        "Alternate extreme values to challenge local greedy assumptions.",
    ),
    "search.boundary_positions": (
        "edge-indices",
        "Boundary Index Positions",
        "Place target at index 0, index n-1, or single-element boundary.",
    ),
    "search.missing_target": (
        "edge-indices",
        "Missing Boundary Target",
        "Probe targets outside or between array elements.",
    ),
    "search.repeated_target": (
        "duplicate-cluster",
        "Repeated Target Cluster",
        "Repeat target value to test first/last occurrence binary search boundaries.",
    ),
    "array.max_size": (
        "boundary-extrema",
        "Maximum Size Stress",
        "Exercise upper-bound array sizes within engine limits.",
    ),
    "complexity.worst_case": (
        "boundary-extrema",
        "Worst-Case Boundary Stress",
        "Exercise upper-bound input patterns for complexity limits.",
    ),
    "array.zero_heavy": (
        "zero-duplicate-prefix",
        "Zero-Heavy / Duplicate Prefix",
        "Include zero-dominated sequences to expose zero/prefix edge cases.",
    ),
    "array.increasing": (
        "edge-indices",
        "Monotonic Increasing",
        "Test sorted ascending boundary behavior.",
    ),
    "array.skewed_values": (
        "boundary-extrema",
        "Skewed Outlier Values",
        "Mix small values with domain extrema.",
    ),
}

# Canonical MistakeCategory -> Sagnik's contracts.py MistakeCategory string
CATEGORY_TO_PRODUCT: dict[MistakeCategory, str] = {
    MistakeCategory.INTEGER_OVERFLOW: "integer_overflow",
    MistakeCategory.INCORRECT_INITIALIZATION: "incorrect_initialization",
    MistakeCategory.OFF_BY_ONE: "off_by_one_error",
    MistakeCategory.MISSING_EDGE_CASE: "missing_edge_cases",
    MistakeCategory.MISSING_SORTING_PREREQUISITE: "invalid_sortedness_assumption",
    MistakeCategory.INCORRECT_GREEDY: "incorrect_greedy_assumption",
    MistakeCategory.DUPLICATE_HANDLING: "duplicate_handling",
    MistakeCategory.BINARY_SEARCH_BOUNDARY: "binary_search_boundary_error",
    MistakeCategory.TIME_COMPLEXITY: "time_complexity_issue",
    MistakeCategory.INVALID_BASE_CASE: "incorrect_base_case",
    MistakeCategory.INCORRECT_RECURRENCE: "unclassified_failure",
    MistakeCategory.STATEMENT_MISINTERPRETATION: "unclassified_failure",
    MistakeCategory.UNKNOWN: "unclassified_failure",
}

PRODUCT_TO_CANONICAL_CATEGORY: dict[str, MistakeCategory] = {
    v: k for k, v in CATEGORY_TO_PRODUCT.items() if k != MistakeCategory.UNKNOWN
}


# --- Product Request / Response Models (aligned with Sagnik's backend/app/schemas/contracts.py) ---

class ProductAnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    problem_id: str = Field(..., min_length=1, max_length=128)
    statement: str = Field(..., min_length=1, max_length=32768)
    constraints: list[str] = Field(default_factory=list, max_length=50)
    formal_schema: dict[str, Any] = Field(default_factory=dict)
    source_code: str = Field(..., min_length=1, max_length=65536)
    mistake_history: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    actor_id: str | None = Field(default=None, max_length=128)


class ProductSuspectedWeakness(BaseModel):
    category: str
    description: str
    suggested_strategy_id: str | None = None
    related_test_id: str | None = None
    verification_status: Literal[
        "verified_execution",
        "ai_hypothesis_unverified",
        "inferred_from_evidence",
        "simulated_mock",
    ] = "ai_hypothesis_unverified"


class ProductTestStrategy(BaseModel):
    strategy_id: str
    name: str
    description: str
    priority: int = 1
    target_category: str | None = None
    source: str = "deterministic"
    parameters: dict[str, Any] = Field(default_factory=dict)


class ProductAIAnalysis(BaseModel):
    schema_version: str = PRODUCT_SCHEMA_VERSION
    suspected_weaknesses: list[ProductSuspectedWeakness] = Field(default_factory=list)
    recommended_strategies: list[ProductTestStrategy] = Field(default_factory=list)
    verification_status: Literal[
        "verified_execution",
        "ai_hypothesis_unverified",
        "inferred_from_evidence",
        "simulated_mock",
    ] = "ai_hypothesis_unverified"
    provider: str | None = None
    model: str | None = None
    summary: str | None = None
    diagnostics: str | None = None
    data_source: str = "real"
    is_simulated: bool = False


class ProductExplainRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    problem_id: str = Field(..., min_length=1, max_length=128)
    statement: str = Field(..., min_length=1, max_length=32768)
    source_code: str = Field(..., min_length=1, max_length=65536)
    validation_report: dict[str, Any] = Field(default_factory=dict)
    actor_id: str | None = Field(default=None, max_length=128)


class ProductProgressiveHint(BaseModel):
    level: int = Field(..., ge=1, le=3)
    title: str
    content: str


class ProductExplanation(BaseModel):
    schema_version: str = PRODUCT_SCHEMA_VERSION
    what_failed: str
    expected_behavior: str
    observed_behavior: str
    investigation_guidance: str
    progressive_hints: list[ProductProgressiveHint] = Field(default_factory=list)
    exposing_input: str | None = None
    inferred_assumption: str | None = None
    suggested_category: str | None = None
    verification_status: Literal[
        "verified_execution",
        "ai_hypothesis_unverified",
        "inferred_from_evidence",
        "simulated_mock",
    ] = "inferred_from_evidence"
    data_source: str = "deterministic_fallback"
    is_simulated: bool = False


def _parse_int_literal(token: str) -> int | None:
    cleaned = token.strip().replace(",", "").replace(" ", "")
    m = re.fullmatch(r"(-?)10\^(\d+)", cleaned)
    if m:
        sign = -1 if m.group(1) == "-" else 1
        return sign * (10 ** int(m.group(2)))
    try:
        return int(cleaned)
    except ValueError:
        return None


def _constraints_to_input_schema(
    problem_id: str,
    statement: str,
    constraints: list[str],
    formal_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build formal JSON Schema bounds, prioritizing authoritative formal_schema over prose parsing."""
    fs = formal_schema or {}
    n_min = int(fs["n_min"]) if isinstance(fs.get("n_min"), int) else 1
    n_max = int(fs["n_max"]) if isinstance(fs.get("n_max"), int) else 100000
    val_min = int(fs["val_min"]) if isinstance(fs.get("val_min"), int) else -1000000000
    val_max = int(fs["val_max"]) if isinstance(fs.get("val_max"), int) else 1000000000

    joined = f"{problem_id} {statement} " + " ".join(constraints)
    lower = joined.lower()

    if not fs:
        for c in constraints:
            m = re.search(r"(-?10\^\d+|-?\d[\d,]*)\s*<=\s*([a-zA-Z_][a-zA-Z0-9_\[\]]*)\s*<=\s*(-?10\^\d+|-?\d[\d,]*)", c)
            if not m:
                continue
            lo = _parse_int_literal(m.group(1))
            var = m.group(2).lower()
            hi = _parse_int_literal(m.group(3))
            if lo is None or hi is None:
                continue
            if var in {"n", "len", "size", "length"}:
                n_min, n_max = lo, hi
            elif "[" in var or var in {"a", "arr", "val", "values", "x", "nums"}:
                val_min, val_max = lo, hi

    fs_type = str(fs.get("type") or "").lower()
    unique_items = (
        bool(fs["unique"])
        if "unique" in fs
        else ("distinct" in lower and "not distinct" not in lower and "duplicate" not in lower)
    )
    x_sorted = (
        True
        if ("sorted" in fs_type or fs.get("sorted") is True)
        else (
            True
            if (not fs and "sorted" in lower and "unsorted" not in lower and "not necessarily sorted" not in lower)
            else False
        )
    )

    required = ["n", "values"]
    properties: dict[str, Any] = {
        "n": {"type": "integer", "minimum": n_min, "maximum": n_max},
        "values": {
            "type": "array",
            "minItems": n_min,
            "maxItems": n_max,
            "uniqueItems": unique_items,
            "x-sorted": x_sorted,
            "items": {"type": "integer", "minimum": val_min, "maximum": val_max},
        },
    }
    if "target" in fs_type or "target_min" in fs or "target_max" in fs:
        t_min = int(fs["target_min"]) if isinstance(fs.get("target_min"), int) else -1000000000
        t_max = int(fs["target_max"]) if isinstance(fs.get("target_max"), int) else 1000000000
        required.insert(1, "target")
        properties["target"] = {"type": "integer", "minimum": t_min, "maximum": t_max}

    return {"type": "object", "required": required, "properties": properties}


def _get_pipeline(request: Request) -> IntelligencePipeline:
    return request.app.state.pipeline


@product_router.post("/analyze", response_model=ProductAIAnalysis)
async def product_analyze(
    req: ProductAnalyzeRequest,
    http_request: Request,
    pipeline: IntelligencePipeline = Depends(_get_pipeline),
) -> ProductAIAnalysis:
    """Product-compatible analysis endpoint for Sagnik's AIServiceAdapter."""
    input_schema = _constraints_to_input_schema(
        req.problem_id, req.statement, req.constraints, formal_schema=req.formal_schema
    )
    resolved_actor = req.actor_id or (http_request.headers.get("x-actor-id") or "").strip() or None
    problem = ProblemSpec(
        problem_id=req.problem_id,
        revision="1",
        title=req.problem_id.replace("-", " ").title(),
        statement=req.statement,
        input_format="; ".join(req.constraints) or "Standard competitive programming input",
        output_format="Standard competitive programming output",
        parser_id="array.product.v1",
        validator_id=f"{req.problem_id}.v1",
        input_schema=input_schema,
        limits=ResourceLimits(time_ms=1000, memory_mb=256, output_bytes=65536),
    )
    submission = Submission(
        submission_id=f"prod-sub-{req.problem_id}",
        problem_id=req.problem_id,
        source=req.source_code,
    )

    # Translate Sagnik's mistake_history dicts into MistakeRecord objects
    records: list[MistakeRecord] = []
    hist_cats: set[str] = set()
    for idx, item in enumerate(req.mistake_history):
        cat_str = str(item.get("category") or "unclassified_failure")
        hist_cats.add(cat_str)
        canonical_cat = PRODUCT_TO_CANONICAL_CATEGORY.get(cat_str, MistakeCategory.UNKNOWN)
        records.append(
            MistakeRecord(
                mistake_id=str(item.get("mistake_id") or f"hist-{idx}"),
                programmer_id=str(item.get("profile_id") or "default"),
                problem_id=str(item.get("problem_id") or req.problem_id),
                submission_id=f"hist-sub-{idx}",
                report_id=f"hist-rep-{idx}",
                counterexample_ids=["hist-ce"],
                observed_failure_kind=FailureKind.OUTPUT_MISMATCH,
                status=MistakeStatus.OPEN,
                created_at="2026-12-12T00:00:00Z",
                suspected_pattern=cat_str,
                mistake_category=canonical_cat,
                classification_status=VerificationStatus.INFERRED_ROOT_CAUSE,
                recurrence_count=max(1, int(item.get("recurrence_count") or 1)),
            )
        )

    internal_res = await pipeline.analyze(
        AnalyzeRequest(
            request_id=f"prod-analyze-{req.problem_id}",
            problem=problem,
            candidate=submission,
            relevant_mistakes=records,
            actor_id=resolved_actor,
        )
    )

    is_mock = internal_res.analysis_source == AnalysisSource.MOCK
    ver_status: Literal["ai_hypothesis_unverified", "simulated_mock"] = (
        "simulated_mock" if is_mock else "ai_hypothesis_unverified"
    )
    data_source = (
        "mock"
        if is_mock
        else "deterministic_fallback"
        if internal_res.analysis_source == AnalysisSource.RULE_BASED
        else "real"
    )

    weaknesses: list[ProductSuspectedWeakness] = []
    for asm in internal_res.assumptions:
        prod_strat_id = KIND_TO_PRODUCT_STRATEGY.get(
            asm.suggested_strategy_kind, ("boundary-extrema", "", "")
        )[0]
        weaknesses.append(
            ProductSuspectedWeakness(
                category=CATEGORY_TO_PRODUCT.get(asm.mistake_category, "unclassified_failure"),
                description=asm.description,
                suggested_strategy_id=prod_strat_id,
                verification_status=ver_status,
            )
        )

    # Map ranked strategies to Raunak's exact product strategy IDs (priority 1 = highest, empty parameters)
    recommended: list[ProductTestStrategy] = []
    seen_prod_ids: set[str] = set()
    for strat in internal_res.strategies:
        prod_id, name, default_desc = KIND_TO_PRODUCT_STRATEGY.get(
            strat.kind, ("boundary-extrema", "Boundary Extrema", strat.rationale)
        )
        if prod_id in seen_prod_ids:
            continue
        seen_prod_ids.add(prod_id)
        target_cat = (
            CATEGORY_TO_PRODUCT.get(strat.mistake_category, "unclassified_failure")
            if strat.mistake_category
            else None
        )
        source = (
            "mistake_memory"
            if target_cat and target_cat in hist_cats
            else ("ai" if strat.origin.value == "ai" else "deterministic")
        )
        recommended.append(
            ProductTestStrategy(
                strategy_id=prod_id,
                name=name,
                description=strat.rationale or default_desc,
                priority=len(recommended) + 1,  # 1 = highest priority per Raunak & Sagnik contract
                target_category=target_cat,
                source=source,
                parameters={},  # Raunak's product adapter requires empty parameters
            )
        )

    diag_notes = list(internal_res.warnings)
    if (
        internal_res.problem_understanding.max_input_size is not None
        and internal_res.problem_understanding.max_input_size > 2048
    ):
        diag_notes.append(
            f"Note: formal n_max={internal_res.problem_understanding.max_input_size}, "
            "while the validation engine currently samples array lengths up to 2048."
        )

    return ProductAIAnalysis(
        schema_version=PRODUCT_SCHEMA_VERSION,
        suspected_weaknesses=weaknesses,
        recommended_strategies=recommended,
        verification_status=ver_status,
        provider=internal_res.provider,
        model=internal_res.model,
        summary=(
            f"Identified {len(weaknesses)} suspected weakness(es) and prioritized "
            f"{len(recommended)} constraint-valid adversarial strategy(ies) "
            f"(source={internal_res.analysis_source.value})."
        ),
        diagnostics="; ".join(diag_notes) if diag_notes else None,
        data_source=data_source,
        is_simulated=is_mock,
    )


@product_router.post("/explain", response_model=ProductExplanation)
async def product_explain(
    req: ProductExplainRequest,
    http_request: Request,
    pipeline: IntelligencePipeline = Depends(_get_pipeline),
) -> ProductExplanation:
    """Product-compatible explanation endpoint wired through IntelligencePipeline.explain().

    Uses the external LLM explanation pipeline when configured and within budget,
    and falls back cleanly to deterministic evidence-grounded explanations otherwise.
    Explicitly distinguishes observed test failures from unverified root-cause hypotheses.
    """
    report = req.validation_report or {}
    verdict = str(report.get("verdict") or "inconclusive")
    results = report.get("results") if isinstance(report.get("results"), list) else []
    report_is_sim = bool(report.get("is_simulated", False))

    failing = next(
        (
            r
            for r in results
            if isinstance(r, dict)
            and str(r.get("verdict", "")) in {"fail", "runtime_error", "time_limit_exceeded"}
        ),
        None,
    )

    # Inconclusive / compile / infrastructure failure
    if verdict in {"inconclusive", "infrastructure_failure", "compilation_error"}:
        return ProductExplanation(
            schema_version=PRODUCT_SCHEMA_VERSION,
            what_failed=f"Validation ended with verdict '{verdict}'; no verified execution counterexample was established.",
            expected_behavior="Clean compilation and valid reference execution are required before diagnosing logic failures.",
            observed_behavior=str(report.get("diagnostics") or f"Verdict reported as '{verdict}'."),
            investigation_guidance="Inspect compiler or engine diagnostics before modifying algorithmic logic.",
            progressive_hints=[],
            exposing_input=None,
            inferred_assumption=None,
            suggested_category="unclassified_failure",
            verification_status="simulated_mock" if report_is_sim else "inferred_from_evidence",
            data_source="deterministic_fallback",
            is_simulated=report_is_sim,
        )

    # No failure found
    if verdict == "no_failure_found" or failing is None:
        passed = report.get("tests_passed", 0)
        executed = report.get("tests_executed", 0)
        return ProductExplanation(
            schema_version=PRODUCT_SCHEMA_VERSION,
            what_failed="No failing test was observed in the executed adversarial suite.",
            expected_behavior="Matches reference output on all executed valid test cases.",
            observed_behavior=f"{passed}/{executed} executed tests matched the reference output.",
            investigation_guidance=(
                "Passing a finite adversarial suite increases confidence but does NOT prove mathematical correctness."
            ),
            progressive_hints=[],
            exposing_input=None,
            inferred_assumption=None,
            suggested_category=None,
            verification_status="simulated_mock" if report_is_sim else "inferred_from_evidence",
            data_source="deterministic_fallback",
            is_simulated=report_is_sim,
        )

    # Failing counterexample present — delegate through the actual IntelligencePipeline.explain()
    ce = failing.get("counterexample") if isinstance(failing.get("counterexample"), dict) else None
    exposing_input = str(
        (ce.get("reduced_input") if ce and ce.get("reduced_input") else failing.get("input_data")) or ""
    )
    expected_out = str(failing.get("expected_output") or "<not supplied>")
    actual_out = str(failing.get("actual_output") or "<not supplied>")
    strat_id = str(failing.get("strategy_id") or "unknown")
    case_verdict = str(failing.get("verdict") or "fail")
    test_id = str(failing.get("test_id") or "prod-test-1")

    failure_kind = (
        FailureKind.TIME_LIMIT
        if case_verdict == "time_limit_exceeded"
        else FailureKind.RUNTIME_ERROR
        if case_verdict == "runtime_error"
        else FailureKind.OUTPUT_MISMATCH
    )

    resolved_actor = req.actor_id or (http_request.headers.get("x-actor-id") or "").strip() or None
    input_schema = _constraints_to_input_schema(req.problem_id, req.statement, [])
    problem_spec = ProblemSpec(
        problem_id=req.problem_id,
        revision="1",
        title=req.problem_id.replace("-", " ").title(),
        statement=req.statement,
        input_format="Standard competitive programming input",
        output_format="Standard competitive programming output",
        parser_id="array.product.v1",
        validator_id=f"{req.problem_id}.v1",
        input_schema=input_schema,
        limits=ResourceLimits(time_ms=1000, memory_mb=256, output_bytes=65536),
    )
    submission = Submission(
        submission_id=f"prod-sub-{req.problem_id}",
        problem_id=req.problem_id,
        source=req.source_code,
    )
    cand_exec_id = f"cand-{test_id}"
    ref_exec_id = f"ref-{test_id}"
    reduced_test_id = f"reduced-{test_id}"
    cand_exec_status = (
        ExecutionStatus.TIME_LIMIT
        if case_verdict == "time_limit_exceeded"
        else ExecutionStatus.RUNTIME_ERROR
        if case_verdict == "runtime_error"
        else ExecutionStatus.COMPLETED
    )
    reduced_tc = TestCase(
        test_id=reduced_test_id,
        problem_id=req.problem_id,
        stdin=exposing_input,
        strategy_ids=[strat_id],
        generation=GenerationInfo(kind=GenerationKind.DETERMINISTIC, strategy_id=strat_id),
        input_validity=InputValidity.VALID,
    )
    canonical_report = ValidationReport(
        report_id=f"prod-rep-{req.problem_id}",
        problem_id=req.problem_id,
        candidate_id=submission.submission_id,
        reference_id=f"prod-ref-{req.problem_id}",
        verdict=Verdict.COUNTEREXAMPLE_FOUND,
        provenance=Provenance.SIMULATED if report_is_sim else Provenance.DETERMINISTIC,
        created_at=utc_now_iso(),
        tests=[reduced_tc],
        executions=[
            ExecutionResult(
                execution_id=cand_exec_id,
                submission_id=submission.submission_id,
                test_id=reduced_test_id,
                stdout=actual_out,
                status=cand_exec_status,
            ),
            ExecutionResult(
                execution_id=ref_exec_id,
                submission_id=f"prod-ref-{req.problem_id}",
                test_id=reduced_test_id,
                stdout=expected_out,
                status=ExecutionStatus.COMPLETED,
            ),
        ],
        counterexamples=[
            Counterexample(
                counterexample_id=f"ce-{test_id}",
                original_test_id=test_id,
                failure_kind=failure_kind,
                candidate_execution_id=cand_exec_id,
                reference_execution_id=ref_exec_id,
                reduced_test=reduced_tc,
                reduction=ReductionInfo(
                    status=ReductionStatus.REDUCED if (ce and ce.get("reduction_succeeded")) else ReductionStatus.UNCHANGED,
                ),
            )
        ],
    )
    exp_resp = await pipeline.explain(
        ExplainRequest(
            request_id=f"prod-explain-{req.problem_id}",
            problem=problem_spec,
            candidate=submission,
            validation_report=canonical_report,
            actor_id=resolved_actor,
        )
    )
    primary = exp_resp.explanations[0] if exp_resp.explanations else None
    titles = {1: "Conceptual Check", 2: "Evidence Connection", 3: "Directional Guidance"}
    prod_hints = [
        ProductProgressiveHint(level=h.level, title=titles.get(h.level, f"Hint {h.level}"), content=h.text)
        for h in (primary.hints if primary else [])
    ]

    # Strategy failure is observed evidence; root cause remains an inferred hypothesis (never proven by strategy name alone)
    inferred_cat = primary.suggested_mistake_category if primary else MistakeCategory.UNKNOWN
    prod_cat = CATEGORY_TO_PRODUCT.get(inferred_cat, "unclassified_failure")
    is_mock = exp_resp.analysis_source == AnalysisSource.MOCK
    is_live = (not is_mock) and (exp_resp.analysis_source != AnalysisSource.RULE_BASED)
    data_source = "mock" if (is_mock or report_is_sim) else ("ai_service" if is_live else "deterministic_fallback")

    return ProductExplanation(
        schema_version=PRODUCT_SCHEMA_VERSION,
        what_failed=(
            primary.failure_summary
            if primary
            else f"Observed '{case_verdict}' on strategy '{strat_id}' (test '{test_id}')."
        ),
        expected_behavior=primary.expected_behavior if primary else f"Expected reference output: {expected_out!r}",
        observed_behavior=primary.observed_behavior if primary else f"Observed candidate output: {actual_out!r}",
        investigation_guidance=(
            primary.conceptual_explanation
            if primary
            else f"Trace your solution on the reduced exposing input under strategy '{strat_id}'."
        ),
        progressive_hints=prod_hints,
        exposing_input=exposing_input,
        inferred_assumption=(
            f"Unverified hypothesis (failed strategy '{strat_id}' is observed evidence, not proof of root cause): "
            f"{(primary.root_cause_hypothesis if primary and primary.root_cause_hypothesis else prod_cat.replace('_', ' '))}"
        ),
        suggested_category=prod_cat,
        verification_status="simulated_mock" if (report_is_sim or is_mock) else "inferred_from_evidence",
        data_source=data_source,
        is_simulated=report_is_sim or is_mock,
    )
