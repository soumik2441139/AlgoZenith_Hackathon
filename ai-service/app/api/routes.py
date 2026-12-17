"""FastAPI HTTP endpoints for CodeDNA AI Intelligence Service."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.config import Settings
from app.explanations import build_deterministic_explanations
from app.intelligence import IntelligencePipeline, compute_personalization, understand_problem
from app.prompts import PROMPT_VERSION
from app.schemas import (
    AnalysisSource,
    AnalyzeRequest,
    AnalyzeResponse,
    CapabilitiesResponse,
    ExplainRequest,
    ExplainResponse,
    HealthResponse,
    HintsRequest,
    HintsResponse,
    MistakeCategory,
    ModelWrongApproachesRequest,
    ModelWrongApproachesResponse,
    PrioritizeStrategiesRequest,
    PrioritizeStrategiesResponse,
    ResponseStatus,
)
from app.strategies import list_registry_capabilities, rank_and_filter_strategies

router = APIRouter()


def get_pipeline(request: Request) -> IntelligencePipeline:
    return request.app.state.pipeline


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


@router.get("/health", response_model=HealthResponse, tags=["system"])
async def health(settings: Settings = Depends(get_app_settings)) -> HealthResponse:
    """Service liveness and provider readiness (never triggers paid external AI calls)."""
    mode = settings.effective_mode()
    return HealthResponse(
        service=settings.service_name,
        version=settings.service_version,
        schema_version=settings.schema_version,
        status="ok",
        provider_mode=mode,
        provider="mock" if mode == "mock" else settings.ai_provider,
        model="simulated-fixture-v1" if mode == "mock" else settings.ai_model,
        external_ai_enabled=settings.ai_enabled and not settings.use_mock_ai,
        credentials_configured=settings.has_credentials(),
        fallback_available=True,
    )


@router.get("/capabilities", response_model=CapabilitiesResponse, tags=["system"])
async def capabilities(settings: Settings = Depends(get_app_settings)) -> CapabilitiesResponse:
    """Describe supported languages, mistake categories, strategy registry, and limitations."""
    return CapabilitiesResponse(
        service=settings.service_name,
        version=settings.service_version,
        schema_version=settings.schema_version,
        strategy_registry_version=settings.strategy_registry_version,
        prompt_version=PROMPT_VERSION,
        supported_languages=["cpp17"],
        supported_analysis_tasks=[
            "problem_understanding",
            "source_code_reasoning",
            "assumption_detection",
            "wrong_approach_modeling",
            "adversarial_strategy_recommendation",
            "strategy_prioritization",
            "evidence_grounded_explanation",
            "counterexample_interpretation",
            "progressive_reasoning_hints",
            "mistake_aware_personalization",
        ],
        supported_mistake_categories=[c.value for c in MistakeCategory],
        supported_strategies=list_registry_capabilities(),
        provider_mode=settings.effective_mode(),
        limitations=[
            "Does not compile or execute C++17 source code; relies on validation-engine for deterministic verdicts.",
            "Algorithmic assumptions and inferred root causes are hypotheses until verified by execution.",
            "Prompt-injection defenses reduce risk but cannot guarantee complete immunity against novel adversarial phrasing.",
        ],
    )


@router.post("/v1/analyze", response_model=AnalyzeResponse, tags=["intelligence"])
async def analyze(
    req: AnalyzeRequest,
    pipeline: IntelligencePipeline = Depends(get_pipeline),
) -> AnalyzeResponse:
    """Analyze problem constraints and C++17 candidate submission to produce hypotheses and ranked strategies."""
    return await pipeline.analyze(req)


@router.post(
    "/v1/model-wrong-approaches",
    response_model=ModelWrongApproachesResponse,
    tags=["intelligence"],
)
async def model_wrong_approaches(
    req: ModelWrongApproachesRequest,
    pipeline: IntelligencePipeline = Depends(get_pipeline),
) -> ModelWrongApproachesResponse:
    """Model distinct likely wrong approaches and targeted test strategies (Problem Setter Mode)."""
    return await pipeline.model_wrong_approaches(req)


@router.post("/v1/explain", response_model=ExplainResponse, tags=["intelligence"])
async def explain(
    req: ExplainRequest,
    pipeline: IntelligencePipeline = Depends(get_pipeline),
) -> ExplainResponse:
    """Generate evidence-grounded failure explanations, counterexample interpretation, and progressive hints."""
    from app.explanations.evidence_diagnosis import build_evidence_diagnosis, enforce_verdict_immutability

    resp = await pipeline.explain(req)
    diagnosis = build_evidence_diagnosis(
        problem=req.problem,
        candidate=req.candidate,
        report=req.validation_report,
        previous_assumptions=req.previous_assumptions,
        ai_mode=req.ai_mode,
    )
    resp.evidence_diagnosis = enforce_verdict_immutability(req.validation_report.verdict.value, diagnosis)
    return resp


@router.post("/v1/hints", response_model=HintsResponse, tags=["intelligence"])
async def hints(
    req: HintsRequest,
    settings: Settings = Depends(get_app_settings),
) -> HintsResponse:
    """Return progressive reasoning hints (all levels or up to current_hint_level)."""
    explanations = build_deterministic_explanations(
        problem=req.problem,
        candidate=req.candidate,
        report=req.validation_report,
    )
    primary = next((e for e in explanations if e.hints), None)
    if primary is None:
        return HintsResponse(
            schema_version=settings.schema_version,
            request_id=req.request_id,
            status=ResponseStatus.SUCCESS,
            analysis_source=AnalysisSource.RULE_BASED,
            counterexample_id=None,
            hints=[],
            warnings=["No failing counterexample with actionable hints in the supplied ValidationReport."],
        )

    selected_hints = (
        primary.hints
        if req.return_all_levels
        else [h for h in primary.hints if h.level <= req.current_hint_level]
    )
    return HintsResponse(
        schema_version=settings.schema_version,
        request_id=req.request_id,
        status=ResponseStatus.SUCCESS,
        analysis_source=AnalysisSource.RULE_BASED,
        counterexample_id=primary.counterexample_id,
        hints=selected_hints,
    )


@router.post(
    "/v1/prioritize-strategies",
    response_model=PrioritizeStrategiesResponse,
    tags=["intelligence"],
)
async def prioritize_strategies(
    req: PrioritizeStrategiesRequest,
    settings: Settings = Depends(get_app_settings),
) -> PrioritizeStrategiesResponse:
    """Validate and deterministically prioritize strategies using formal constraints and mistake history."""
    understanding = understand_problem(req.problem)
    personalization = compute_personalization(
        records=req.relevant_mistakes,
        current_submission_id=req.submission_id,
        understanding=understanding,
    )
    ranked, rejected = rank_and_filter_strategies(
        candidates=req.candidate_strategies,
        understanding=understanding,
        historical_category_boosts=personalization.category_boosts,
        historical_strategy_boosts=personalization.strategy_boosts,
        max_strategies=req.max_strategies,
    )
    return PrioritizeStrategiesResponse(
        schema_version=settings.schema_version,
        request_id=req.request_id,
        status=ResponseStatus.SUCCESS,
        strategies=ranked,
        personalization_summary=personalization.summary,
        rejected_strategies=rejected,
    )
