"""Competitive programming platform adapter registry."""

from .atcoder import AtCoderPlatformAdapter
from .base import (
    NormalizedExternalProblem,
    NormalizedSampleTestCase,
    PlatformAdapter,
    PlatformAdapterRegistry,
    PlatformCapabilities,
)
from .codechef import CodeChefPlatformAdapter
from .codeforces import CodeforcesPlatformAdapter
from .leetcode import LeetCodePlatformAdapter


def build_default_platform_registry() -> PlatformAdapterRegistry:
    registry = PlatformAdapterRegistry()
    registry.register(CodeforcesPlatformAdapter())
    registry.register(LeetCodePlatformAdapter())
    registry.register(CodeChefPlatformAdapter())
    registry.register(AtCoderPlatformAdapter())
    return registry


__all__ = [
    "AtCoderPlatformAdapter",
    "CodeChefPlatformAdapter",
    "CodeforcesPlatformAdapter",
    "LeetCodePlatformAdapter",
    "NormalizedExternalProblem",
    "NormalizedSampleTestCase",
    "PlatformAdapter",
    "PlatformAdapterRegistry",
    "PlatformCapabilities",
    "build_default_platform_registry",
]
