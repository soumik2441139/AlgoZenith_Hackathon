"""Runtime feature flags for CodeDNA V2 platform capabilities.

All flags default to safe, backwards-compatible values so existing V1/staging
behavior is preserved unless explicitly opted in via environment variables.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class FeatureFlags:
    """Strongly typed runtime feature flags."""

    batch_execution: bool = True
    compile_cache: bool = False
    intelligent_scheduler: bool = True
    async_minimization: bool = True
    progressive_events: bool = True
    evidence_ai_v2: bool = True
    provider_auto_select: bool = False

    def as_dict(self) -> dict[str, bool]:
        return asdict(self)


def get_feature_flags() -> FeatureFlags:
    """Load feature flags from environment variables with safe defaults."""
    return FeatureFlags(
        batch_execution=_env_bool("FF_BATCH_EXECUTION", True),
        compile_cache=_env_bool("FF_COMPILE_CACHE", False),
        intelligent_scheduler=_env_bool("FF_INTELLIGENT_SCHEDULER", True),
        async_minimization=_env_bool("FF_ASYNC_MINIMIZATION", True),
        progressive_events=_env_bool("FF_PROGRESSIVE_EVENTS", True),
        evidence_ai_v2=_env_bool("FF_EVIDENCE_AI_V2", True),
        provider_auto_select=_env_bool("FF_PROVIDER_AUTO_SELECT", False),
    )
