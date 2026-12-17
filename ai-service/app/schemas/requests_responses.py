"""HTTP request and response schemas for all CodeDNA AI Service endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import (
    AnalysisSource,
    MistakeCategory,
    ResponseStatus,
    StructuredError,
    VersionedEnvelope,
    utc_now_iso,
)
from app.schemas.contracts import (
    Assumption,
    Explanation,
    Hypothesis,
    LearningHint,
    MistakeRecord,
    ProblemSpec,
    Submission,
    TestStrategy,
    ValidationReport,
    WrongApproach,
)


class ProblemUnderstanding(BaseModel):
    model_config = ConfigDict(extra="ignore")

    computational_objective: str
    input_characteristics: list[str] = Field(default_factory=list)
    output_requirements: str
    boundary_conditions: list[str] = Field(default_factory=list)
    allows_negative_values: bool | Literal["unknown"] = "unknown"
    allows_duplicates: bool | Literal["unknown"] = "unknown"
    guaranteed_sorted: bool | Literal["unknown"] = "unknown"
    allows_empty_input: bool | Literal["unknown"] = "unknown"
    overflow_risk_from_constraints: bool | Literal["unknown"] = "unknown"
    min_input_size: int | None = None
    max_input_size: int | None = None
    min_element_value: int | None = None
    max_element_value: int | None = None
    potential_complexity_requirement: str = "unknown"
    common_failure_categories: list[MistakeCategory] = Field(default_factory=list)
    statement_schema_inconsistencies: list[str] = Field(default_factory=list)
    unknown_properties: list[str] = Field(default_factory=list)


class SourceAnalysis(BaseModel):
    model_config = ConfigDict(extra="ignore")

    likely_algorithmic_approach: str
    control_flow_structures: list[str] = Field(default_factory=list)
    data_structures_used: list[str] = Field(default_factory=list)
    initialization_observations: list[str] = Field(default_factory=list)
    arithmetic_types_used: list[str] = Field(default_factory=list)
    uses_sorting: bool = False
    uses_two_pointers: bool = False
    uses_binary_search: bool = False
    uses_recursion: bool = False
    potential_complexity_hint: str = "unknown"
    assumed_preconditions: list[str] = Field(default_factory=list)
    uncertainty_notes: list[str] = Field(default_factory=list)


class PersonalizationSummary(BaseModel):
    model_config = ConfigDict(extra="ignore")

    history_records_received: int = 0
    relevant_records_used: int = 0
    ignored_same_submission_records: int = 0
    ignored_unverified_or_irrelevant_records: int = 0
    boosted_strategy_kinds: list[str] = Field(default_factory=list)
    rationale: list[str] = Field(default_factory=list)
    recommended_reasoning_focus: list[str] = Field(default_factory=list)


class AnalysisConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_external_ai: bool = True
    include_deterministic_assumptions: bool = True
    max_strategies: int = Field(default=8, ge=1, le=20)
    include_wrong_approaches: bool = True
    user_priority_categories: list[MistakeCategory] = Field(default_factory=list, max_length=6)


class AnalyzeRequest(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    problem: ProblemSpec
    candidate: Submission
    supported_strategies: list[str] | None = Field(default=None, max_length=64)
    strategy_registry_version: str = Field(default="1.0", max_length=32)
    relevant_mistakes: list[MistakeRecord] = Field(default_factory=list, max_length=100)
    previous_validation_report: ValidationReport | None = None
    analysis_config: AnalysisConfig = Field(default_factory=AnalysisConfig)
    actor_id: str | None = Field(default=None, max_length=128)


class AnalyzeResponse(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    analysis_id: str
    submission_id: str
    status: ResponseStatus
    analysis_source: AnalysisSource
    provider: str
    model: str
    prompt_version: str
    problem_understanding: ProblemUnderstanding
    source_analysis: SourceAnalysis
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    assumptions: list[Assumption] = Field(default_factory=list)
    wrong_approaches: list[WrongApproach] = Field(default_factory=list)
    strategies: list[TestStrategy] = Field(default_factory=list)
    personalization_summary: PersonalizationSummary | None = None
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    timing_ms: float | None = None
    token_usage: dict[str, int] | None = None
    error: StructuredError | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class ModelWrongApproachesRequest(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    problem: ProblemSpec
    supported_strategies: list[str] | None = Field(default=None, max_length=64)
    max_approaches: int = Field(default=5, ge=1, le=10)
    allow_external_ai: bool = True


class ModelWrongApproachesResponse(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    status: ResponseStatus
    analysis_source: AnalysisSource
    provider: str
    model: str
    problem_understanding: ProblemUnderstanding
    wrong_approaches: list[WrongApproach] = Field(default_factory=list)
    strategies: list[TestStrategy] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    timing_ms: float | None = None
    error: StructuredError | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class ExplainRequest(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    problem: ProblemSpec
    candidate: Submission
    validation_report: ValidationReport
    previous_assumptions: list[Assumption] = Field(default_factory=list, max_length=32)
    allow_external_ai: bool = True
    ai_mode: Literal["fast", "deep"] = "fast"
    actor_id: str | None = Field(default=None, max_length=128)


class ExplainResponse(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    status: ResponseStatus
    analysis_source: AnalysisSource
    provider: str
    model: str
    explanations: list[Explanation] = Field(default_factory=list)
    evidence_diagnosis: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    timing_ms: float | None = None
    token_usage: dict[str, int] | None = None
    error: StructuredError | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class HintsRequest(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    problem: ProblemSpec
    candidate: Submission
    validation_report: ValidationReport
    current_hint_level: int = Field(default=1, ge=1, le=3)
    return_all_levels: bool = True


class HintsResponse(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    status: ResponseStatus
    analysis_source: AnalysisSource
    counterexample_id: str | None = None
    hints: list[LearningHint] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)


class PrioritizeStrategiesRequest(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    problem: ProblemSpec
    submission_id: str
    candidate_strategies: list[TestStrategy] = Field(..., max_length=64)
    relevant_mistakes: list[MistakeRecord] = Field(default_factory=list, max_length=100)
    max_strategies: int = Field(default=8, ge=1, le=20)


class PrioritizeStrategiesResponse(VersionedEnvelope):
    model_config = ConfigDict(extra="ignore")

    status: ResponseStatus
    strategies: list[TestStrategy] = Field(default_factory=list)
    personalization_summary: PersonalizationSummary
    rejected_strategies: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service: str
    version: str
    schema_version: str
    status: Literal["ok", "degraded"]
    provider_mode: Literal["mock", "fallback", "live_configured", "live_unconfigured"]
    provider: str
    model: str
    external_ai_enabled: bool
    credentials_configured: bool
    fallback_available: bool = True
    timestamp: str = Field(default_factory=utc_now_iso)


class CapabilitiesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service: str
    version: str
    schema_version: str
    strategy_registry_version: str
    prompt_version: str
    supported_languages: list[str]
    supported_analysis_tasks: list[str]
    supported_mistake_categories: list[str]
    supported_strategies: list[dict[str, Any]]
    provider_mode: str
    limitations: list[str]
