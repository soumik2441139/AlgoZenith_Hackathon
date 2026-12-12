"""Approved Adversarial Strategy Registry and constraint-compatibility validator.

Coordinated with Raunak's validation-engine. Unknown strategy kinds or unsafe parameters
are rejected before ever leaving the AI service.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from app.schemas import MistakeCategory, ProblemUnderstanding, TestStrategy
from app.security import validate_safe_parameter_value


@dataclass(frozen=True)
class StrategyDefinition:
    kind: str
    description: str
    category: MistakeCategory
    allowed_params: dict[str, type | tuple[type, ...]] = field(default_factory=dict)
    estimated_cost: int = 1  # 1 (cheap) .. 5 (expensive)
    requires_negative_allowed: bool = False
    requires_duplicates_allowed: bool = False
    requires_unsorted_allowed: bool = False
    requires_sorted_or_search: bool = False
    requires_overflow_risk: bool = False
    requires_empty_allowed: bool = False


STRATEGY_REGISTRY: dict[str, StrategyDefinition] = {
    "array.min_size": StrategyDefinition(
        kind="array.min_size",
        description="Minimum valid input size (e.g. n = min_n) to test boundary and base-case handling.",
        category=MistakeCategory.MISSING_EDGE_CASE,
        allowed_params={"count": int, "value_mode": str},
        estimated_cost=1,
    ),
    "array.max_size": StrategyDefinition(
        kind="array.max_size",
        description="Near-maximum valid input size to stress loops and complexity limits.",
        category=MistakeCategory.TIME_COMPLEXITY,
        allowed_params={"length": int, "pattern": str},
        estimated_cost=4,
    ),
    "array.negative_only": StrategyDefinition(
        kind="array.negative_only",
        description="Strictly negative element values to expose zero-initialization or non-negative assumptions.",
        category=MistakeCategory.INCORRECT_INITIALIZATION,
        allowed_params={"max_length": int, "count": int},
        estimated_cost=1,
        requires_negative_allowed=True,
    ),
    "array.zero_heavy": StrategyDefinition(
        kind="array.zero_heavy",
        description="Arrays dominated by zero values to expose division, sign, or empty-accumulator bugs.",
        category=MistakeCategory.MISSING_EDGE_CASE,
        allowed_params={"max_length": int, "zero_ratio": (int, float)},
        estimated_cost=1,
    ),
    "array.extreme_values": StrategyDefinition(
        kind="array.extreme_values",
        description="Elements at exact minimum and maximum permitted bounds.",
        category=MistakeCategory.INTEGER_OVERFLOW,
        allowed_params={"max_length": int, "include_min": bool, "include_max": bool},
        estimated_cost=1,
    ),
    "array.overflow_sum": StrategyDefinition(
        kind="array.overflow_sum",
        description="Large values whose sum or intermediate product exceeds 32-bit signed integer limits.",
        category=MistakeCategory.INTEGER_OVERFLOW,
        allowed_params={"length": int, "bias": str},
        estimated_cost=2,
        requires_overflow_risk=True,
    ),
    "array.duplicate_heavy": StrategyDefinition(
        kind="array.duplicate_heavy",
        description="Repeated elements to expose uniqueness assumptions or broken tie-breaking.",
        category=MistakeCategory.DUPLICATE_HANDLING,
        allowed_params={"max_length": int, "distinct_values": int},
        estimated_cost=1,
        requires_duplicates_allowed=True,
    ),
    "array.all_equal": StrategyDefinition(
        kind="array.all_equal",
        description="Every element identical to expose strict-inequality or partition bugs.",
        category=MistakeCategory.DUPLICATE_HANDLING,
        allowed_params={"length": int},
        estimated_cost=1,
        requires_duplicates_allowed=True,
    ),
    "array.increasing": StrategyDefinition(
        kind="array.increasing",
        description="Monotonically increasing sequence.",
        category=MistakeCategory.OFF_BY_ONE,
        allowed_params={"length": int, "strict": bool},
        estimated_cost=1,
    ),
    "array.decreasing": StrategyDefinition(
        kind="array.decreasing",
        description="Monotonically decreasing sequence to expose sorted-ascending assumptions.",
        category=MistakeCategory.MISSING_SORTING_PREREQUISITE,
        allowed_params={"length": int, "strict": bool},
        estimated_cost=1,
        requires_unsorted_allowed=True,
    ),
    "array.unsorted": StrategyDefinition(
        kind="array.unsorted",
        description="Deliberately unsorted array where order-dependent logic (e.g. two pointers) fails.",
        category=MistakeCategory.MISSING_SORTING_PREREQUISITE,
        allowed_params={"max_length": int, "count": int},
        estimated_cost=1,
        requires_unsorted_allowed=True,
    ),
    "array.alternating_high_low": StrategyDefinition(
        kind="array.alternating_high_low",
        description="Alternating extreme high and low values to break local greedy assumptions.",
        category=MistakeCategory.INCORRECT_GREEDY,
        allowed_params={"length": int},
        estimated_cost=2,
        requires_unsorted_allowed=True,
    ),
    "array.skewed_values": StrategyDefinition(
        kind="array.skewed_values",
        description="One outlier value mixed with small values to test greedy or prefix-sum edge cases.",
        category=MistakeCategory.INCORRECT_GREEDY,
        allowed_params={"length": int},
        estimated_cost=2,
    ),
    "search.boundary_positions": StrategyDefinition(
        kind="search.boundary_positions",
        description="Target placed at index 0, index n-1, or single-element array to expose binary search off-by-one bugs.",
        category=MistakeCategory.BINARY_SEARCH_BOUNDARY,
        allowed_params={"positions": list, "min_length": int, "max_length": int},
        estimated_cost=1,
    ),
    "search.missing_target": StrategyDefinition(
        kind="search.missing_target",
        description="Target absent (below min, above max, and between adjacent values) to test termination conditions.",
        category=MistakeCategory.BINARY_SEARCH_BOUNDARY,
        allowed_params={"cases": list, "max_length": int},
        estimated_cost=1,
    ),
    "search.repeated_target": StrategyDefinition(
        kind="search.repeated_target",
        description="Target appears multiple times to verify first/last occurrence or count handling.",
        category=MistakeCategory.DUPLICATE_HANDLING,
        allowed_params={"max_length": int},
        estimated_cost=1,
        requires_duplicates_allowed=True,
    ),
    "complexity.worst_case": StrategyDefinition(
        kind="complexity.worst_case",
        description="Adversarial input structured to trigger worst-case quadratic or exponential behavior.",
        category=MistakeCategory.TIME_COMPLEXITY,
        allowed_params={"length": int, "pattern": str},
        estimated_cost=5,
    ),
}

# Safe, explicit alias mapping for common LLM naming variations
STRATEGY_ALIASES: dict[str, str] = {
    "negative_only": "array.negative_only",
    "all_negative": "array.negative_only",
    "min_size": "array.min_size",
    "minimum_size": "array.min_size",
    "single_element": "array.min_size",
    "max_size": "array.max_size",
    "overflow": "array.overflow_sum",
    "overflow_sum": "array.overflow_sum",
    "large_values": "array.extreme_values",
    "extreme_values": "array.extreme_values",
    "duplicates": "array.duplicate_heavy",
    "duplicate_heavy": "array.duplicate_heavy",
    "all_equal": "array.all_equal",
    "unsorted": "array.unsorted",
    "unsorted_array": "array.unsorted",
    "decreasing": "array.decreasing",
    "increasing": "array.increasing",
    "boundary_target": "search.boundary_positions",
    "boundary_positions": "search.boundary_positions",
    "missing_target": "search.missing_target",
    "repeated_target": "search.repeated_target",
    "worst_case": "complexity.worst_case",
}


def resolve_strategy_kind(
    kind: str, allowed_subset: set[str] | None = None
) -> str | None:
    """Resolve an exact or explicitly aliased strategy kind against the approved registry."""
    normalized = kind.strip().lower()
    canonical = normalized if normalized in STRATEGY_REGISTRY else STRATEGY_ALIASES.get(normalized)
    if canonical is None:
        return None
    if allowed_subset is not None and canonical not in allowed_subset:
        return None
    return canonical


def validate_strategy(
    strategy: TestStrategy,
    understanding: ProblemUnderstanding,
    allowed_subset: set[str] | None = None,
) -> tuple[bool, str | None, TestStrategy | None]:
    """Validate strategy kind, parameters, and compatibility with formal problem constraints."""
    canonical = resolve_strategy_kind(strategy.kind, allowed_subset=allowed_subset)
    if canonical is None:
        return False, f"Unsupported strategy kind '{strategy.kind}'.", None

    defn = STRATEGY_REGISTRY[canonical]

    # Validate parameter safety (no executable payloads, URLs, or oversized values)
    try:
        validate_safe_parameter_value(strategy.parameters, path=f"strategy[{canonical}].parameters")
    except ValueError as exc:
        return False, str(exc), None

    # Validate parameter keys and types against registry definition
    cleaned_params: dict[str, Any] = {}
    for key, val in strategy.parameters.items():
        if key not in defn.allowed_params:
            return False, f"Unsupported parameter '{key}' for strategy '{canonical}'.", None
        expected_type = defn.allowed_params[key]
        # bool is a subclass of int in Python; guard explicitly for int and (int, float)
        if expected_type in {int, (int, float)} and isinstance(val, bool):
            return False, f"Parameter '{key}' must be numeric, not boolean.", None
        if not isinstance(val, expected_type):
            return False, f"Parameter '{key}' has invalid type '{type(val).__name__}'.", None
        if isinstance(val, float) and not math.isfinite(val):
            return False, f"Parameter '{key}' must be a finite number.", None
        if isinstance(val, int) and key in {"length", "max_length", "min_length", "count"}:
            if val < 1:
                return False, f"Parameter '{key}' must be >= 1.", None
            if understanding.max_input_size is not None and key in {"length", "max_length", "min_length"}:
                val = min(val, understanding.max_input_size)
            if understanding.min_input_size is not None and key in {"length", "max_length", "min_length"}:
                val = max(val, understanding.min_input_size)
        cleaned_params[key] = val

    # Enforce formal constraint compatibility
    if defn.requires_negative_allowed and understanding.allows_negative_values is False:
        return False, f"Strategy '{canonical}' requires negative values, which are disallowed by constraints.", None

    if defn.requires_duplicates_allowed and understanding.allows_duplicates is False:
        return False, f"Strategy '{canonical}' requires duplicates, but elements must be distinct.", None

    if defn.requires_unsorted_allowed and understanding.guaranteed_sorted is True:
        return False, f"Strategy '{canonical}' generates unsorted input, but input is guaranteed sorted.", None

    if defn.requires_empty_allowed and understanding.allows_empty_input is False:
        return False, f"Strategy '{canonical}' requires empty input, which is disallowed by constraints.", None

    if defn.requires_overflow_risk and understanding.overflow_risk_from_constraints is False:
        return False, f"Strategy '{canonical}' targets 32-bit overflow, which cannot occur under formal constraints.", None

    if (
        canonical == "array.zero_heavy"
        and understanding.min_element_value is not None
        and understanding.min_element_value > 0
    ):
        return False, "Strategy 'array.zero_heavy' requires zero to be within the permitted value range.", None

    updated = strategy.model_copy(
        update={
            "kind": canonical,
            "parameters": cleaned_params,
            "mistake_category": strategy.mistake_category or defn.category,
        }
    )
    return True, None, updated


def list_registry_capabilities() -> list[dict[str, Any]]:
    """Return machine-readable metadata for GET /capabilities."""
    return [
        {
            "kind": defn.kind,
            "description": defn.description,
            "mistake_category": defn.category.value,
            "allowed_parameters": list(defn.allowed_params.keys()),
            "estimated_cost": defn.estimated_cost,
        }
        for defn in STRATEGY_REGISTRY.values()
    ]
