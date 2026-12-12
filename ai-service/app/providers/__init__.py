"""Provider factory and exports."""

from __future__ import annotations

from app.config import Settings
from app.providers.base import BaseAIProvider, ProviderError, ProviderErrorKind, ProviderResult
from app.providers.mock_provider import MockAIProvider
from app.providers.openai_compat import OpenAICompatProvider


def create_provider(settings: Settings) -> BaseAIProvider | None:
    """Return the configured provider, or None when running in strict fallback mode."""
    if settings.use_mock_ai:
        return MockAIProvider()
    if not settings.ai_enabled:
        return None
    provider = OpenAICompatProvider(settings)
    if not provider.is_available():
        return None
    return provider


__all__ = [
    "BaseAIProvider",
    "MockAIProvider",
    "OpenAICompatProvider",
    "ProviderError",
    "ProviderErrorKind",
    "ProviderResult",
    "create_provider",
]
