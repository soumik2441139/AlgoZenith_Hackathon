from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .inputs import ProblemSpec, TestCase, TestStrategy


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Identifier = Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_.-]+$")]
Stdin = Annotated[str, StringConstraints(max_length=524288)]
RunStatus = Literal[
    "ok", "compile_error", "runtime_error", "timeout", "memory_limit",
    "output_limit", "infrastructure_error",
]
Outcome = Literal["match", "wrong_answer", "runtime_error", "timeout", "memory_limit",
                  "output_limit", "reference_failure", "infrastructure_error"]
Verdict = Literal["verified_failure", "no_failure_found", "inconclusive"]


class StructuredError(Model):
    code: str
    message: str
    retryable: bool = False
    fields: list[dict] = Field(default_factory=list)


class ErrorEnvelope(Model):
    error: StructuredError


class Submission(Model):
    id: Identifier
    language: Literal["cpp17"] = "cpp17"
    source: str = Field(min_length=1, max_length=65536)


class Limits(Model):
    wall_seconds: float = Field(default=60, ge=1, le=180)
    compile_seconds: float = Field(default=15, ge=1, le=30)
    run_seconds: float = Field(default=4, ge=0.1, le=10)
    reduction_seconds: float = Field(default=12, ge=0, le=60)
    reduction_attempts: int = Field(default=16, ge=0, le=64)


class InputRequest(Model):
    problem: ProblemSpec
    stdin: Stdin


class InputResponse(Model):
    valid: Literal[True] = True
    canonical_stdin: str


class GenerateRequest(Model):
    problem: ProblemSpec
    strategies: list[TestStrategy] = Field(default_factory=list, max_length=24)
    seed: int = Field(default=0, ge=0, le=4294967295)
    count: int = Field(default=8, ge=1, le=32)


class GeneratedTests(Model):
    schema_version: Literal["1"] = "1"
    seed: int
    cases: list[TestCase]
    warnings: list[StructuredError]


class WorkRequest(GenerateRequest):
    reference: Submission
    limits: Limits = Field(default_factory=Limits)
    validation_profile: Literal["fast", "thorough"] = "thorough"
    historical_mistake_categories: list[str] = Field(default_factory=list)


class ValidationRequest(WorkRequest):
    candidate: Submission
    async_minimization: bool = False

    @model_validator(mode="after")
    def distinct_submissions(self):
        if self.candidate.id == self.reference.id:
            raise ValueError("candidate and reference IDs must differ")
        return self


class MinimizeRequest(ValidationRequest):
    stdin: Stdin


class MutationRequest(WorkRequest):
    mutants: list[Submission] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def distinct_submissions(self):
        ids = {self.reference.id, *(submission.id for submission in self.mutants)}
        if len(ids) != len(self.mutants) + 1:
            raise ValueError("reference and mutant IDs must be unique")
        return self


class ExecutionResult(Model):
    status: RunStatus
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    exit_code: int | None = None


class CaseEvidence(Model):
    case: TestCase
    outcome: Outcome
    reference: ExecutionResult
    candidate: ExecutionResult | None = None
    description: str


class Counterexample(Model):
    original: CaseEvidence
    reduced: CaseEvidence
    original_complexity: list[int]
    reduced_complexity: list[int]
    attempts: int
    duration_ms: int
    completed: bool
    stop_reason: Literal["search_exhausted", "attempt_limit", "time_limit", "infrastructure_error"]


class Replay(Model):
    engine_version: Literal["1.0.0"] = "1.0.0"
    problem_id: str
    problem_version: str
    reference_id: str
    reference_source_sha256: str
    submission_source_sha256: dict[str, str]
    seed: int
    requested_strategies: list[TestStrategy]
    requested_count: int
    runner: str
    case_order: list[str]
    limits: Limits


class ValidationReport(Model):
    schema_version: Literal["1"] = "1"
    problem: ProblemSpec
    candidate_id: str
    verdict: Verdict
    complete: bool
    planned_cases: int
    first_failure_ms: int | None = None
    duration_ms: int | None = None
    replay: Replay
    cases: list[CaseEvidence] = Field(default_factory=list)
    reference_compile: ExecutionResult | None = None
    candidate_compile: ExecutionResult | None = None
    counterexample: Counterexample | None = None
    minimization_status: Literal["pending", "running", "completed", "failed", "timed_out", "skipped"] | None = None
    validation_profile: Literal["fast", "thorough"] = "thorough"
    generation_metadata: dict[str, Any] | None = None
    metrics: dict[str, Any] | None = None
    warnings: list[StructuredError] = Field(default_factory=list)
    error: StructuredError | None = None


class MutantResult(Model):
    id: str
    status: Literal["detected", "survived", "compile_invalid", "inconclusive"]
    compile: ExecutionResult | None = None
    detected_by: list[str] = Field(default_factory=list)
    cases: list[CaseEvidence] = Field(default_factory=list)


class MutationReport(Model):
    schema_version: Literal["1"] = "1"
    problem: ProblemSpec
    complete: bool
    duration_ms: int | None = None
    replay: Replay
    reference_compile: ExecutionResult | None
    cases: list[TestCase]
    reference_cases: dict[str, ExecutionResult]
    mutants: list[MutantResult]
    supplied: int
    executable: int
    detected: int
    surviving: int
    compile_invalid: int
    inconclusive: int
    detection_rate: float | None
    test_effectiveness: float | None
    validation_profile: Literal["fast", "thorough"] = "thorough"
    generation_metadata: dict[str, Any] | None = None
    metrics: dict[str, Any] | None = None
    warnings: list[StructuredError] = Field(default_factory=list)
    error: StructuredError | None = None
