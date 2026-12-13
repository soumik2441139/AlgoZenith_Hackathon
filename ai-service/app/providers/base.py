"""Base AI Provider interface and normalized error model."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ProviderErrorKind(str, Enum):
    COST_CONTROL = "cost_control"
    AUTH_ERROR = "auth_error"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    MALFORMED_RESPONSE = "malformed_response"
    CONTEXT_LENGTH = "context_length"
    UNSUPPORTED_MODEL = "unsupported_model"
    INVALID_CONFIG = "invalid_config"


class ProviderError(Exception):
    """Normalized, secret-free error raised by AI providers."""

    def __init__(
        self,
        kind: ProviderErrorKind,
        message: str,
        retryable: bool = False,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retryable = retryable
        self.status_code = status_code


@dataclass(frozen=True)
class ProviderResult:
    provider: str
    model: str
    parsed_json: dict[str, Any]
    raw_text: str = ""
    token_usage: dict[str, int] | None = None
    retries_used: int = 0
    is_mock: bool = False
    warnings: list[str] = field(default_factory=list)


class BaseAIProvider(ABC):
    """Replaceable AI provider contract."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Short provider identifier."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Configured model identifier."""

    @abstractmethod
    def is_available(self) -> bool:
        """Return whether provider is configured to accept requests (no network call)."""

    @abstractmethod
    async def generate_json(
        self,
        messages: list[dict[str, str]],
        task_name: str,
        max_output_tokens: int | None = None,
    ) -> ProviderResult:
        """Generate a validated JSON dictionary from the provider."""
