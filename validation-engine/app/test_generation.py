"""Intelligent, reproducible, deduplicated test generation pipeline (Performance V2).

Enhances deterministic adversarial test generation with:
  - Canonical normalized testcase hashing (removes true duplicates without collapsing
    semantically distinct inputs).
  - Historical mistake-category strategy prioritization (never uses unverified AI as
    authoritative testcases).
  - FAST and THOROUGH validation profiles with explicit coverage metadata.
  - 100% seed reproducibility for identical inputs.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .inputs import TestCase, generate_tests
from .models import GenerateRequest, GeneratedTests, StructuredError, TestStrategy

# Maps persisted Mistake Memory categories to high-signal deterministic strategies.
MISTAKE_TO_STRATEGIES: dict[str, tuple[str, ...]] = {
    "incorrect_initialization": ("all_negative", "min", "single"),
    "integer_overflow": ("overflow", "max", "large_values"),
    "duplicate_handling": ("duplicates", "all_equal"),
    "boundary_error": ("min", "max", "single", "boundary"),
    "off_by_one": ("min", "max", "single", "boundary"),
    "unsorted_assumption": ("unsorted", "reverse_sorted", "alternating"),
    "time_limit_exceeded": ("max", "large_input", "stress"),
    "runtime_error": ("min", "single", "boundary", "all_negative"),
}

HIGH_SIGNAL_FAST_STRATEGIES: tuple[str, ...] = (
    "all_negative",
    "overflow",
    "duplicates",
    "min",
    "max",
    "all_equal",
    "unsorted",
    "alternating",
)

FAST_PROFILE_MAX_TESTS = 8


def normalize_case_hash(stdin: str) -> str:
    """Compute a canonical SHA-256 hash for a testcase stdin without merging distinct semantics.

    Normalizes CRLF -> LF and strips trailing spaces per line plus trailing empty lines,
    while preserving token ordering, values, and internal line boundaries.
    """
    lines = [line.rstrip(" \t") for line in stdin.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    canonical = "\n".join(lines) + "\n"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def prioritize_strategies(
    requested: list[TestStrategy],
    *,
    historical_mistake_categories: list[str] | None = None,
    profile: str = "thorough",
) -> list[TestStrategy]:
    """Return deterministically prioritized strategies boosted by historical mistakes and profile."""
    scores: dict[str, int] = {}
    order: list[str] = []

    def _add(strategy_id: str, priority: int) -> None:
        sid = strategy_id.strip()
        if not sid:
            return
        if sid not in scores:
            order.append(sid)
            scores[sid] = priority
        else:
            scores[sid] = max(scores[sid], priority)

    for s in requested:
        _add(s.id, int(s.priority))

    # Boost strategies linked to persisted Mistake Memory categories.
    for cat in historical_mistake_categories or []:
        for sid in MISTAKE_TO_STRATEGIES.get(cat.strip().lower(), ()):
            _add(sid, 120)

    if profile == "fast":
        # Ensure high-signal deterministic categories rank ahead of pure random.
        for idx, sid in enumerate(HIGH_SIGNAL_FAST_STRATEGIES):
            if sid in scores:
                scores[sid] = max(scores[sid], 110 - idx)
        if "random" in scores:
            scores["random"] = min(scores["random"], 40)

    ranked = sorted(order, key=lambda sid: (-scores[sid], order.index(sid)))
    return [TestStrategy(id=sid, priority=min(100, max(1, scores[sid]))) for sid in ranked]


def generate_v2(
    request: GenerateRequest,
    *,
    profile: str = "thorough",
    historical_mistake_categories: list[str] | None = None,
) -> tuple[GeneratedTests, dict[str, Any]]:
    """Generate a reproducible, deduplicated, and prioritized test suite with explicit metadata."""
    effective_profile = "fast" if str(profile).strip().lower() == "fast" else "thorough"
    effective_count = (
        min(int(request.count), FAST_PROFILE_MAX_TESTS)
        if effective_profile == "fast"
        else int(request.count)
    )
    prioritized = prioritize_strategies(
        list(request.strategies),
        historical_mistake_categories=historical_mistake_categories,
        profile=effective_profile,
    )

    raw_cases, notes = generate_tests(request.problem, prioritized, request.seed, effective_count)
    warnings = [
        StructuredError(
            code="unsupported_strategy" if note.startswith("Unsupported strategy:") else "generation_limited",
            message=note,
        )
        for note in notes
    ]

    # Canonical normalized-hash deduplication preserving deterministic order.
    unique_cases: list[TestCase] = []
    seen_hashes: set[str] = set()
    category_coverage: dict[str, int] = {}
    for case in raw_cases:
        h = normalize_case_hash(case.stdin)
        if h in seen_hashes:
            continue
        seen_hashes.add(h)
        unique_cases.append(case)
        category_coverage[case.strategy] = category_coverage.get(case.strategy, 0) + 1

    deduplicated_count = max(0, len(raw_cases) - len(unique_cases))
    metadata: dict[str, Any] = {
        "profile": effective_profile,
        "seed": int(request.seed),
        "requested_count": int(request.count),
        "effective_count": int(effective_count),
        "generated_count": len(raw_cases),
        "unique_count": len(unique_cases),
        "deduplicated_count": deduplicated_count,
        "category_coverage": category_coverage,
        "strategies_used": [s.id for s in prioritized],
        "historical_mistake_boost": list(historical_mistake_categories or []),
        "exhaustive": False,
    }
    return GeneratedTests(seed=request.seed, cases=unique_cases, warnings=warnings), metadata
