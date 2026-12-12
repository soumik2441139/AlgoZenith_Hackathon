"""Shared enumerations, version validation, and structured error contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


SUPPORTED_MAJOR_VERSION = "1"
CURRENT_SCHEMA_VERSION = "1.0"


def utc_now_iso() -> str:
    """Return current UTC timestamp in RFC 3339 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def validate_schema_version(value: str) -> str:
    """Validate that schema_version is a supported 1.x or 1.x.y version."""
    parts = value.strip().split(".")
    if len(parts) not in {2, 3} or not all(p.isdigit() for p in parts):
        raise ValueError(f"Invalid schema_version '{value}'. Expected '<major>.<minor>' or '<major>.<minor>.<patch>'.")
    if parts[0] != SUPPORTED_MAJOR_VERSION:
        raise ValueError(
            f"Unsupported schema_version '{value}'. Supported major version is {SUPPORTED_MAJOR_VERSION}.x."
        )
    return value.strip()


class AnalysisSource(str, Enum):
    AI_ASSISTED = "ai_assisted"
    RULE_BASED = "rule_based"
    MOCK = "mock"
    HYBRID = "hybrid"


class ResponseStatus(str, Enum):
    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    FALLBACK_USED = "fallback_used"
    INVALID_REQUEST = "invalid_request"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    UNSUPPORTED_PROBLEM = "unsupported_problem"
    INVALID_PROVIDER_RESPONSE = "invalid_provider_response"
    INTERNAL_SERVICE_ERROR = "internal_service_error"


class VerificationStatus(str, Enum):
    SUSPECTED_WEAKNESS = "suspected_weakness"
    AI_HYPOTHESIS = "ai_hypothesis"
    DETERMINISTICALLY_OBSERVED = "deterministically_observed"
    INFERRED_ROOT_CAUSE = "inferred_root_cause"
    CONFIRMED_ROOT_CAUSE = "confirmed_root_cause"
    UNVERIFIED_EXPLANATION = "unverified_explanation"
    USER_REPORTED_CORRECTION = "user_reported_correction"


class MistakeCategory(str, Enum):
    INCORRECT_INITIALIZATION = "incorrect_initialization"
    INTEGER_OVERFLOW = "integer_overflow"
    MISSING_SORTING_PREREQUISITE = "missing_sorting_prerequisite"
    BINARY_SEARCH_BOUNDARY = "binary_search_boundary"
    DUPLICATE_HANDLING = "duplicate_handling"
    OFF_BY_ONE = "off_by_one"
    MISSING_EDGE_CASE = "missing_edge_case"
    INCORRECT_GREEDY = "incorrect_greedy"
    INCORRECT_RECURRENCE = "incorrect_recurrence"
    INVALID_BASE_CASE = "invalid_base_case"
    TIME_COMPLEXITY = "time_complexity"
    STATEMENT_MISINTERPRETATION = "statement_misinterpretation"
    UNKNOWN = "unknown"


class ComparatorKind(str, Enum):
    TOKENS = "tokens"
    EXACT = "exact"


class SubmissionLanguage(str, Enum):
    CPP17 = "cpp17"


class SubmissionRole(str, Enum):
    CANDIDATE = "candidate"
    REFERENCE = "reference"
    MUTANT = "mutant"


class StrategyOrigin(str, Enum):
    PREDEFINED = "predefined"
    AI = "ai"
    USER = "user"
    DETERMINISTIC = "deterministic"
    HYBRID = "hybrid"


class GenerationKind(str, Enum):
    CURATED = "curated"
    DETERMINISTIC = "deterministic"
    RANDOMIZED = "randomized"
    REDUCED = "reduced"


class InputValidity(str, Enum):
    VALID = "valid"
    INVALID = "invalid"
    UNCHECKED = "unchecked"


class ExecutionStatus(str, Enum):
    COMPLETED = "completed"
    COMPILE_ERROR = "compile_error"
    RUNTIME_ERROR = "runtime_error"
    TIME_LIMIT = "time_limit"
    MEMORY_LIMIT = "memory_limit"
    OUTPUT_LIMIT = "output_limit"
    SANDBOX_ERROR = "sandbox_error"


class ComparisonOutcome(str, Enum):
    MATCH = "match"
    MISMATCH = "mismatch"
    CANDIDATE_FAILURE = "candidate_failure"
    INCONCLUSIVE = "inconclusive"


class FailureKind(str, Enum):
    OUTPUT_MISMATCH = "output_mismatch"
    RUNTIME_ERROR = "runtime_error"
    TIME_LIMIT = "time_limit"
    MEMORY_LIMIT = "memory_limit"
    OUTPUT_LIMIT = "output_limit"


class ReductionStatus(str, Enum):
    REDUCED = "reduced"
    UNCHANGED = "unchanged"
    BUDGET_EXHAUSTED = "budget_exhausted"
    NOT_ATTEMPTED = "not_attempted"


class Verdict(str, Enum):
    COUNTEREXAMPLE_FOUND = "counterexample_found"
    NO_FAILURE_OBSERVED = "no_failure_observed"
    INCONCLUSIVE = "inconclusive"


class Provenance(str, Enum):
    DETERMINISTIC = "deterministic"
    SIMULATED = "simulated"


class MistakeStatus(str, Enum):
    OPEN = "open"
    RESOLVED = "resolved"


class FieldError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=256)
    message: str = Field(..., min_length=1, max_length=512)


class StructuredError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., min_length=1, max_length=100)
    message: str = Field(..., min_length=1, max_length=1000)
    request_id: str = Field(..., min_length=1, max_length=128)
    component: str = Field(default="ai", pattern="^(backend|ai|engine|database)$")
    retryable: bool = False
    field_errors: list[FieldError] | None = None
    diagnostic_id: str | None = Field(default=None, max_length=128)


class VersionedEnvelope(BaseModel):
    """Base mixin enforcing schema_version 1.x and request_id."""

    schema_version: str = Field(default=CURRENT_SCHEMA_VERSION, max_length=16)
    request_id: str = Field(..., min_length=1, max_length=128)

    @field_validator("schema_version")
    @classmethod
    def _check_version(cls, v: str) -> str:
        return validate_schema_version(v)


def safe_truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def normalize_dict_safe(data: dict[str, Any], max_keys: int = 32) -> dict[str, Any]:
    """Ensure parameter dictionaries are bounded."""
    if len(data) > max_keys:
        raise ValueError(f"Parameter dictionary exceeds maximum allowed keys ({max_keys}).")
    return data
