"""Versioned Pydantic v2 contracts for CodeDNA (schema_version = 1.0.0)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

SCHEMA_VERSION = "1.0.0"
MAX_TEST_COUNT = 32
MAX_MUTANT_COUNT = 10


class WorkflowState(str, Enum):
    created = "created"
    queued = "queued"
    analyzing = "analyzing"
    validating = "validating"
    explaining = "explaining"
    persisting = "persisting"
    completed = "completed"
    partially_completed = "partially_completed"
    failed = "failed"
    cancelled = "cancelled"


class Verdict(str, Enum):
    no_failure_found = "no_failure_found"
    verified_failure_found = "verified_failure_found"
    compilation_error = "compilation_error"
    runtime_error = "runtime_error"
    time_limit_exceeded = "time_limit_exceeded"
    inconclusive = "inconclusive"
    infrastructure_failure = "infrastructure_failure"
    partially_completed = "partially_completed"


class TestVerdict(str, Enum):
    pass_ = "pass"
    fail = "fail"
    compilation_error = "compilation_error"
    runtime_error = "runtime_error"
    time_limit_exceeded = "time_limit_exceeded"
    inconclusive = "inconclusive"
    not_executed = "not_executed"


class VerificationStatus(str, Enum):
    verified_execution = "verified_execution"
    ai_hypothesis_unverified = "ai_hypothesis_unverified"
    inferred_from_evidence = "inferred_from_evidence"
    simulated_mock = "simulated_mock"


class MistakeCategory(str, Enum):
    integer_overflow = "integer_overflow"
    incorrect_initialization = "incorrect_initialization"
    off_by_one_error = "off_by_one_error"
    missing_edge_cases = "missing_edge_cases"
    invalid_sortedness_assumption = "invalid_sortedness_assumption"
    incorrect_greedy_assumption = "incorrect_greedy_assumption"
    duplicate_handling = "duplicate_handling"
    binary_search_boundary_error = "binary_search_boundary_error"
    time_complexity_issue = "time_complexity_issue"
    incorrect_base_case = "incorrect_base_case"
    unclassified_failure = "unclassified_failure"


class ClassificationStatus(str, Enum):
    confirmed = "confirmed"
    inferred = "inferred"
    manually_corrected = "manually_corrected"


class CorrectionStatus(str, Enum):
    unresolved = "unresolved"
    resolved = "resolved"
    reoccurred = "reoccurred"


class StructuredError(BaseModel):
    code: str
    message: str
    service: str
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class SampleCase(BaseModel):
    input: str
    output: str
    explanation: str | None = None


class TestStrategy(BaseModel):
    strategy_id: str
    name: str
    description: str
    priority: int = 1
    target_category: str | None = None
    source: str = "deterministic"  # deterministic | ai | mistake_memory
    parameters: dict[str, Any] = Field(default_factory=dict)


class ProblemSpec(BaseModel):
    schema_version: str = SCHEMA_VERSION
    problem_id: str
    title: str
    statement: str
    input_format: str
    output_format: str
    constraints: list[str]
    sample_cases: list[SampleCase]
    difficulty: str = "Medium"
    category: str = "unclassified_failure"
    formal_schema: dict[str, Any] = Field(default_factory=dict)
    default_strategies: list[TestStrategy] = Field(default_factory=list)
    supported_languages: list[str] = Field(default_factory=lambda: ["cpp17"])
    flawed_candidate: str | None = None
    is_curated: bool = True


class ProblemCreateRequest(BaseModel):
    problem_id: str = Field(..., min_length=3, max_length=64, pattern=r"^[a-z0-9-]+$")
    title: str = Field(..., min_length=3, max_length=200)
    difficulty: str = "Medium"
    category: str = "unclassified_failure"
    statement: str = Field(..., min_length=10)
    input_format: str = Field(..., min_length=3)
    output_format: str = Field(..., min_length=1)
    constraints: list[str] = Field(default_factory=list)
    formal_schema: dict[str, Any] = Field(default_factory=dict)
    sample_cases: list[SampleCase] = Field(default_factory=list)
    reference_solution: str = Field(..., min_length=10)
    flawed_candidate: str = ""
    hints: list[str] = Field(default_factory=list)


class Submission(BaseModel):
    submission_id: str
    problem_id: str
    profile_id: str
    source_code: str
    language: str = "cpp17"
    revision_number: int = 1
    parent_submission_id: str | None = None
    label: str | None = None
    created_at: str


class TestCase(BaseModel):
    test_id: str
    input_data: str
    strategy_id: str
    expected_output: str | None = None
    description: str | None = None
    complexity_metric: int | None = None


class Counterexample(BaseModel):
    original_input: str
    reduced_input: str
    reduction_succeeded: bool
    original_complexity: int | None = None
    reduced_complexity: int | None = None
    reduction_attempts: int | None = None
    budget_exhausted: bool = False
    complexity_metric_name: str | None = "character_length"


class ExecutionResult(BaseModel):
    test_id: str
    input_data: str
    verdict: TestVerdict
    strategy_id: str
    execution_status: str
    expected_output: str | None = None
    actual_output: str | None = None
    runtime_ms: float | None = None
    memory_kb: int | None = None
    diagnostics: str | None = None
    counterexample: Counterexample | None = None


class ValidationReport(BaseModel):
    schema_version: str = SCHEMA_VERSION
    verdict: Verdict
    tests_requested: int | None = None
    tests_generated: int | None = None
    tests_executed: int = 0
    tests_passed: int = 0
    tests_failed: int = 0
    tests_inconclusive: int = 0
    results: list[ExecutionResult] = Field(default_factory=list)
    duration_ms: float | None = None
    strategies_used: list[str] = Field(default_factory=list)
    seed: int | None = None
    runtime_info: str | None = None
    diagnostics: str | None = None
    minimization_status: Literal["pending", "running", "completed", "failed", "timed_out", "skipped"] | None = None
    validation_profile: Literal["fast", "thorough"] = "thorough"
    generation_metadata: dict[str, Any] | None = None
    metrics: dict[str, Any] | None = None
    error: StructuredError | None = None
    data_source: str = "mock"
    is_simulated: bool = True


class SuspectedWeakness(BaseModel):
    category: str
    description: str
    suggested_strategy_id: str | None = None
    related_test_id: str | None = None
    verification_status: VerificationStatus = VerificationStatus.ai_hypothesis_unverified


class AIAnalysis(BaseModel):
    schema_version: str = SCHEMA_VERSION
    suspected_weaknesses: list[SuspectedWeakness] = Field(default_factory=list)
    recommended_strategies: list[TestStrategy] = Field(default_factory=list)
    verification_status: VerificationStatus = VerificationStatus.ai_hypothesis_unverified
    provider: str | None = None
    model: str | None = None
    summary: str | None = None
    diagnostics: str | None = None
    data_source: str = "mock"
    is_simulated: bool = True


class ProgressiveHint(BaseModel):
    level: int = Field(..., ge=1, le=3)
    title: str
    content: str


class Explanation(BaseModel):
    schema_version: str = SCHEMA_VERSION
    what_failed: str
    expected_behavior: str
    observed_behavior: str
    investigation_guidance: str
    progressive_hints: list[ProgressiveHint] = Field(default_factory=list)
    exposing_input: str | None = None
    inferred_assumption: str | None = None
    suggested_category: str | None = None
    verification_status: VerificationStatus = VerificationStatus.inferred_from_evidence
    evidence_diagnosis: dict[str, Any] | None = None
    data_source: str = "deterministic_fallback"
    is_simulated: bool = False


class MutantInput(BaseModel):
    mutant_id: str
    name: str
    source_code: str
    category: str = "unclassified_failure"


class MutantSummary(BaseModel):
    mutant_id: str
    name: str
    category: str
    compile_status: Literal["compiled", "compilation_error", "inconclusive", "not_attempted"]
    detected: bool
    detected_by_test_ids: list[str] = Field(default_factory=list)
    status: Literal["detected", "surviving", "compilation_invalid", "inconclusive"]


class MatrixRow(BaseModel):
    test_id: str
    strategy_id: str
    input_preview: str
    cells: dict[str, Literal["detected", "no_failure", "inconclusive", "not_executed"]]


class MutationReport(BaseModel):
    schema_version: str = SCHEMA_VERSION
    total_mutants: int
    executable_mutants: int
    compilation_invalid_mutants: int
    detected_mutants: int
    surviving_mutants: int
    inconclusive_mutants: int = 0
    complete: bool = True
    mutation_detection_rate_available: bool = True
    mutation_detection_rate: float | None = None
    tests_requested: int | None = None
    tests_generated: int
    tests_executed: int
    mutants: list[MutantSummary]
    matrix: list[MatrixRow]
    duration_ms: float | None = None
    diagnostics: str | None = None
    error: StructuredError | None = None
    data_source: str = "mock"
    is_simulated: bool = True


class MistakeRecord(BaseModel):
    mistake_id: str
    fingerprint: str
    profile_id: str
    category: str
    problem_id: str
    submission_id: str
    session_id: str
    last_session_id: str
    affected_problems: list[str] = Field(default_factory=list)
    counterexample_input: str | None = None
    verified_behavior: str | None = None
    inferred_explanation: str | None = None
    hints: list[str] = Field(default_factory=list)
    classification_status: ClassificationStatus
    correction_status: CorrectionStatus
    recurrence_count: int
    is_simulated: bool = False
    first_observed_at: str
    last_observed_at: str


class MistakeUpdateRequest(BaseModel):
    category: str | None = None
    classification_status: ClassificationStatus | None = None
    correction_status: CorrectionStatus | None = None


class WorkflowStage(BaseModel):
    stage: str
    label: str
    status: Literal["pending", "running", "completed", "partially_completed", "skipped", "failed"]
    detail: str | None = None


class WorkflowStatus(BaseModel):
    session_id: str
    status: WorkflowState
    stages: list[WorkflowStage]
    started_at: str | None = None
    completed_at: str | None = None
    error: StructuredError | None = None


class ValidationSessionRequest(BaseModel):
    problem_id: str
    source_code: str = Field(..., min_length=1)
    language: Literal["cpp17"] = "cpp17"
    test_count: int = Field(default=20, ge=5, le=MAX_TEST_COUNT)
    seed: int = Field(default=42, ge=0, le=2147483647)
    budget_seconds: float = Field(default=10.0, ge=1.0, le=60.0)
    selected_strategies: list[str] = Field(default_factory=list)
    ai_analysis_enabled: bool = True
    mistake_prioritization_enabled: bool = True
    minimization_enabled: bool = True
    async_minimization: bool = False
    validation_profile: Literal["fast", "thorough"] = "thorough"
    ai_mode: Literal["fast", "deep"] = "fast"
    label: str | None = None
    parent_submission_id: str | None = None


class RevalidateRequest(BaseModel):
    source_code: str = Field(..., min_length=1)
    language: Literal["cpp17"] = "cpp17"
    test_count: int = Field(default=20, ge=5, le=MAX_TEST_COUNT)
    seed: int = Field(default=42, ge=0, le=2147483647)
    ai_analysis_enabled: bool = True
    mistake_prioritization_enabled: bool = True
    minimization_enabled: bool = True
    async_minimization: bool = False
    validation_profile: Literal["fast", "thorough"] = "thorough"
    ai_mode: Literal["fast", "deep"] = "fast"
    label: str | None = None


class TestSuiteEvaluateRequest(BaseModel):
    problem_id: str
    reference_solution: str | None = None
    mutants: list[MutantInput] = Field(..., min_length=1, max_length=MAX_MUTANT_COUNT)
    test_count: int = Field(default=20, ge=5, le=MAX_TEST_COUNT)
    seed: int = Field(default=42, ge=0, le=2147483647)
    ai_analysis_enabled: bool = True


class AuthRegisterRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    display_name: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=8, max_length=72)


class AuthLoginRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    password: str = Field(..., min_length=1, max_length=72)
