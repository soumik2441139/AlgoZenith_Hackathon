"""Shared v1 domain contracts aligned with docs/INITIALIZATION.md."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import (
    ComparatorKind,
    ComparisonOutcome,
    ExecutionStatus,
    FailureKind,
    GenerationKind,
    InputValidity,
    MistakeCategory,
    MistakeStatus,
    Provenance,
    ReductionStatus,
    StrategyOrigin,
    StructuredError,
    SubmissionLanguage,
    SubmissionRole,
    Verdict,
    VerificationStatus,
)


class ResourceLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    time_ms: int = Field(..., ge=1, le=60000)
    memory_mb: int = Field(..., ge=1, le=4096)
    output_bytes: int = Field(..., ge=1, le=10485760)


class SampleCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stdin: str = Field(..., max_length=16384)
    stdout: str = Field(..., max_length=16384)


class ProblemSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    problem_id: str = Field(..., min_length=1, max_length=128)
    revision: str = Field(default="1", min_length=1, max_length=32)
    title: str = Field(..., min_length=1, max_length=256)
    statement: str = Field(..., min_length=1, max_length=32768)
    input_format: str = Field(..., min_length=1, max_length=8192)
    output_format: str = Field(..., min_length=1, max_length=8192)
    parser_id: str = Field(..., min_length=1, max_length=128)
    validator_id: str = Field(..., min_length=1, max_length=128)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    comparator: ComparatorKind = ComparatorKind.TOKENS
    limits: ResourceLimits
    samples: list[SampleCase] = Field(default_factory=list, max_length=20)
    reference_id: str | None = Field(default=None, max_length=128)
    tags: list[str] = Field(default_factory=list, max_length=20)


class Submission(BaseModel):
    model_config = ConfigDict(extra="ignore")

    submission_id: str = Field(..., min_length=1, max_length=128)
    problem_id: str = Field(..., min_length=1, max_length=128)
    problem_revision: str = Field(default="1", min_length=1, max_length=32)
    source: str = Field(..., min_length=1, max_length=65536)
    language: SubmissionLanguage = SubmissionLanguage.CPP17
    role: SubmissionRole = SubmissionRole.CANDIDATE
    parent_submission_id: str | None = Field(default=None, max_length=128)


class TestStrategy(BaseModel):
    model_config = ConfigDict(extra="ignore")

    strategy_id: str = Field(..., min_length=1, max_length=128)
    kind: str = Field(..., min_length=1, max_length=128)
    rationale: str = Field(..., min_length=1, max_length=1000)
    parameters: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(..., ge=0, le=100)
    origin: StrategyOrigin = StrategyOrigin.DETERMINISTIC
    suspected_approach: str | None = Field(default=None, max_length=512)
    targeted_assumption_id: str | None = Field(default=None, max_length=128)
    mistake_category: MistakeCategory | None = None
    applicable_constraints: list[str] = Field(default_factory=list, max_length=16)
    reproducibility_metadata: dict[str, Any] | None = None


class GenerationInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: GenerationKind
    seed: int | None = None


class TestCase(BaseModel):
    model_config = ConfigDict(extra="ignore")

    test_id: str = Field(..., min_length=1, max_length=128)
    problem_id: str = Field(..., min_length=1, max_length=128)
    problem_revision: str = Field(default="1", min_length=1, max_length=32)
    stdin: str = Field(..., max_length=65536)
    strategy_ids: list[str] = Field(default_factory=list, max_length=32)
    generation: GenerationInfo
    input_validity: InputValidity
    validation_errors: list[str] | None = None


class ExecutionResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    execution_id: str = Field(..., min_length=1, max_length=128)
    submission_id: str = Field(..., min_length=1, max_length=128)
    test_id: str = Field(..., min_length=1, max_length=128)
    stdout: str = Field(default="", max_length=65536)
    stderr: str = Field(default="", max_length=32768)
    runner_version: str = Field(default="unknown", max_length=64)
    environment_digest: str = Field(default="unknown", max_length=128)
    status: ExecutionStatus
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    exit_code: int | None = None
    duration_ms: float | None = Field(default=None, ge=0.0)
    peak_memory_kb: int | None = Field(default=None, ge=0)
    diagnostics: str | None = Field(default=None, max_length=8192)


class ComparisonEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    test_id: str = Field(..., min_length=1, max_length=128)
    candidate_execution_id: str = Field(..., min_length=1, max_length=128)
    reference_execution_id: str = Field(..., min_length=1, max_length=128)
    outcome: ComparisonOutcome


class ReductionInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: ReductionStatus
    attempts: int = Field(default=0, ge=0)
    minimality: Literal["not_proven"] = "not_proven"


class Counterexample(BaseModel):
    model_config = ConfigDict(extra="ignore")

    counterexample_id: str = Field(..., min_length=1, max_length=128)
    original_test_id: str = Field(..., min_length=1, max_length=128)
    candidate_execution_id: str = Field(..., min_length=1, max_length=128)
    reference_execution_id: str = Field(..., min_length=1, max_length=128)
    reduced_test: TestCase
    failure_kind: FailureKind
    reduction: ReductionInfo


class ValidationReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    report_id: str = Field(..., min_length=1, max_length=128)
    problem_id: str = Field(..., min_length=1, max_length=128)
    problem_revision: str = Field(default="1", min_length=1, max_length=32)
    candidate_id: str = Field(..., min_length=1, max_length=128)
    reference_id: str = Field(..., min_length=1, max_length=128)
    verdict: Verdict
    provenance: Provenance
    seed: int = 0
    tests: list[TestCase] = Field(default_factory=list, max_length=500)
    executions: list[ExecutionResult] = Field(default_factory=list, max_length=1000)
    comparisons: list[ComparisonEntry] = Field(default_factory=list, max_length=500)
    counterexamples: list[Counterexample] = Field(default_factory=list, max_length=100)
    errors: list[StructuredError] = Field(default_factory=list, max_length=100)
    created_at: str = Field(..., min_length=1, max_length=64)


class MutationResultEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mutant_id: str
    test_id: str
    report_id: str | None = None
    outcome: Literal["detected", "survived", "inconclusive", "invalid_mutant"]


class MutationReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mutation_report_id: str
    problem_id: str
    problem_revision: str = "1"
    reference_id: str
    mutant_ids: list[str] = Field(default_factory=list)
    test_ids: list[str] = Field(default_factory=list)
    results: list[MutationResultEntry] = Field(default_factory=list)
    eligible_mutants: int = Field(..., ge=0)
    detected_mutants: int = Field(..., ge=0)
    detection_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    provenance: Provenance


class MistakeRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mistake_id: str = Field(..., min_length=1, max_length=128)
    programmer_id: str = Field(..., min_length=1, max_length=128)
    problem_id: str = Field(..., min_length=1, max_length=128)
    problem_revision: str = Field(default="1", min_length=1, max_length=32)
    submission_id: str = Field(..., min_length=1, max_length=128)
    report_id: str = Field(..., min_length=1, max_length=128)
    counterexample_ids: list[str] = Field(default_factory=list, max_length=32)
    observed_failure_kind: FailureKind
    status: MistakeStatus = MistakeStatus.OPEN
    created_at: str = Field(..., min_length=1, max_length=64)
    suspected_pattern: str | None = Field(default=None, max_length=128)
    mistake_category: MistakeCategory | None = None
    classification_status: VerificationStatus = VerificationStatus.INFERRED_ROOT_CAUSE
    recurrence_count: int = Field(default=1, ge=1, le=10000)
    successful_strategy_kinds: list[str] = Field(default_factory=list, max_length=16)
    resolved_by_submission_id: str | None = Field(default=None, max_length=128)
    resolved_at: str | None = Field(default=None, max_length=64)


class Hypothesis(BaseModel):
    """Lightweight hypothesis entry matching docs/INITIALIZATION.md AIAnalysis.hypotheses."""

    model_config = ConfigDict(extra="ignore")

    hypothesis_id: str = Field(..., min_length=1, max_length=128)
    description: str = Field(..., min_length=1, max_length=1000)
    suspected_approach: str = Field(..., min_length=1, max_length=512)
    verification_status: VerificationStatus = VerificationStatus.AI_HYPOTHESIS


class SourceLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_number: int = Field(..., ge=1)
    excerpt: str = Field(..., min_length=1, max_length=300)


class Assumption(BaseModel):
    """Detailed Module C algorithmic assumption object."""

    model_config = ConfigDict(extra="ignore")

    assumption_id: str = Field(..., min_length=1, max_length=128)
    mistake_category: MistakeCategory
    description: str = Field(..., min_length=1, max_length=1000)
    code_location: SourceLocation | None = None
    problem_property: str = Field(..., min_length=1, max_length=256)
    why_invalid: str = Field(..., min_length=1, max_length=1000)
    suggested_strategy_kind: str = Field(..., min_length=1, max_length=128)
    verification_status: VerificationStatus = VerificationStatus.SUSPECTED_WEAKNESS
    origin: Literal["deterministic", "ai"] = "deterministic"
    supporting_observations: list[str] = Field(default_factory=list, max_length=10)


class WrongApproach(BaseModel):
    """Module D modeled wrong approach."""

    model_config = ConfigDict(extra="ignore")

    approach_id: str = Field(..., min_length=1, max_length=128)
    mistake_category: MistakeCategory
    description: str = Field(..., min_length=1, max_length=1000)
    underlying_assumption: str = Field(..., min_length=1, max_length=512)
    why_programmers_choose_it: str = Field(..., min_length=1, max_length=512)
    exposing_input_characteristics: str = Field(..., min_length=1, max_length=512)
    recommended_strategy_kinds: list[str] = Field(default_factory=list, max_length=8)
    expected_failure_behavior: str = Field(..., min_length=1, max_length=512)
    verification_status: VerificationStatus = VerificationStatus.AI_HYPOTHESIS


class LearningHint(BaseModel):
    """Module I progressive reasoning hint (level 1..3)."""

    model_config = ConfigDict(extra="forbid")

    level: int = Field(..., ge=1, le=3)
    stage: Literal["conceptual_question", "evidence_connection", "directional_guidance"]
    text: str = Field(..., min_length=1, max_length=800)


class CounterexampleInterpretation(BaseModel):
    """Module H counterexample interpretation."""

    model_config = ConfigDict(extra="ignore")

    counterexample_id: str
    reduction_status: ReductionStatus
    reduction_attempts: int = Field(default=0, ge=0)
    minimality_note: str = "Global minimality is not proven; reduction is bounded by the validation engine."
    key_input_properties: list[str] = Field(default_factory=list, max_length=10)
    preserved_failure_kind: FailureKind
    targeted_assumption_id: str | None = None
    why_easier_to_reason: str = Field(..., max_length=512)
    behavior_difference: str = Field(..., max_length=512)


class Explanation(BaseModel):
    """Module G evidence-grounded explanation."""

    model_config = ConfigDict(extra="ignore")

    explanation_id: str = Field(..., min_length=1, max_length=128)
    report_id: str = Field(..., min_length=1, max_length=128)
    counterexample_id: str | None = Field(default=None, max_length=128)
    failure_summary: str = Field(..., min_length=1, max_length=600)
    observed_facts: list[str] = Field(default_factory=list, max_length=20)
    observed_behavior: str = Field(..., min_length=1, max_length=1000)
    expected_behavior: str = Field(..., min_length=1, max_length=1000)
    evidence_execution_ids: list[str] = Field(default_factory=list, max_length=20)
    root_cause_hypothesis: str | None = Field(default=None, max_length=1000)
    relevant_assumption_id: str | None = Field(default=None, max_length=128)
    conceptual_explanation: str = Field(..., min_length=1, max_length=1000)
    uncertainty_notes: list[str] = Field(default_factory=list, max_length=10)
    counterexample_interpretation: CounterexampleInterpretation | None = None
    hints: list[LearningHint] = Field(default_factory=list, max_length=3)
    suggested_mistake_category: MistakeCategory = MistakeCategory.UNKNOWN
    classification_status: VerificationStatus = VerificationStatus.INFERRED_ROOT_CAUSE
    origin: Literal["ai", "deterministic", "mock", "hybrid"] = "deterministic"
