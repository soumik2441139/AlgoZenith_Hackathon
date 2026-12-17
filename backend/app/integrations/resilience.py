"""Bounded retry, exponential backoff, and normalized error taxonomy for external integrations.

Never retries permanently invalid requests (400/401/403/404/422).
External platform failures are strictly isolated from core C++ validation execution.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, TypeVar

T = TypeVar("T")


class IntegrationError(RuntimeError):
    """Base error for external integration failures."""

    retryable: bool = False
    code: str = "INTEGRATION_ERROR"

    def __init__(self, message: str, *, code: str | None = None, retryable: bool | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable


class IntegrationRateLimitError(IntegrationError):
    retryable = True
    code = "INTEGRATION_RATE_LIMITED"

    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message, code=self.code, retryable=True)
        self.retry_after_seconds = retry_after_seconds


class IntegrationAuthExpiredError(IntegrationError):
    retryable = False
    code = "INTEGRATION_AUTH_EXPIRED"


class IntegrationProviderDownError(IntegrationError):
    retryable = True
    code = "INTEGRATION_PROVIDER_UNAVAILABLE"


class IntegrationTimeoutError(IntegrationError):
    retryable = True
    code = "INTEGRATION_TIMEOUT"


class IntegrationMalformedResponseError(IntegrationError):
    retryable = False
    code = "INTEGRATION_MALFORMED_RESPONSE"


class IntegrationPermanentError(IntegrationError):
    retryable = False
    code = "INTEGRATION_PERMANENT_ERROR"


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff policy for retryable external calls."""

    max_attempts: int = 3
    base_delay_seconds: float = 0.25
    max_delay_seconds: float = 4.0


def execute_with_retry(
    fn: Callable[[], T],
    *,
    policy: RetryPolicy | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """Execute `fn` with bounded exponential backoff on retryable IntegrationError only."""
    cfg = policy or RetryPolicy()
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except IntegrationError as exc:
            if not exc.retryable or attempt >= cfg.max_attempts:
                raise
            delay = min(cfg.max_delay_seconds, cfg.base_delay_seconds * (2 ** (attempt - 1)))
            if isinstance(exc, IntegrationRateLimitError) and exc.retry_after_seconds is not None:
                delay = min(cfg.max_delay_seconds, max(delay, exc.retry_after_seconds))
            sleep_fn(delay)
