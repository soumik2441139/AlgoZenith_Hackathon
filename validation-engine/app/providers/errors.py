"""Provider-independent error taxonomy and typed exceptions for CodeDNA V2."""

from __future__ import annotations

from enum import Enum


class ErrorCategory(str, Enum):
    USER_INPUT_ERROR = "user_input_error"
    COMPILATION_FAILURE = "compilation_failure"
    CANDIDATE_RUNTIME_ERROR = "candidate_runtime_error"
    CANDIDATE_TIMEOUT = "candidate_timeout"
    MEMORY_LIMIT_EXCEEDED = "memory_limit_exceeded"
    OUTPUT_LIMIT_EXCEEDED = "output_limit_exceeded"
    REFERENCE_EXECUTION_FAILURE = "reference_execution_failure"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    SANDBOX_CREATION_FAILURE = "sandbox_creation_failure"
    REMOTE_COMMUNICATION_TIMEOUT = "remote_communication_timeout"
    PROVIDER_QUOTA_EXHAUSTED = "provider_quota_exhausted"
    BUDGET_EXHAUSTED = "budget_exhausted"
    JOB_CANCELLED = "job_cancelled"
    WORKER_LEASE_EXPIRED = "worker_lease_expired"
    PERSISTENCE_FAILURE = "persistence_failure"
    CLEANUP_FAILURE = "cleanup_failure"
    AI_PROVIDER_FAILURE = "ai_provider_failure"
    BACKGROUND_TASK_FAILURE = "background_task_failure"


class ProviderError(RuntimeError):
    """Base exception for execution provider adapter errors."""

    def __init__(
        self,
        message: str,
        *,
        category: ErrorCategory = ErrorCategory.PROVIDER_UNAVAILABLE,
        provider_id: str = "",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.provider_id = provider_id
        self.retryable = retryable


class ProviderConfigurationError(ProviderError):
    """Raised when a provider's configuration or credentials are invalid or missing."""


class ProviderCapabilityError(ProviderError):
    """Raised when a provider cannot satisfy a required capability or security isolation profile."""


class ProviderUnavailableError(ProviderError):
    """Raised when a registered provider is unhealthy or unreachable."""


class ProviderNotFoundError(ProviderError):
    """Raised when a requested provider ID is not registered."""


class DuplicateProviderError(ProviderError):
    """Raised when attempting to register a provider ID that already exists."""


class ProviderFailoverUnsafeError(ProviderError):
    """Raised when mid-validation failover would mix inconsistent execution environments."""
