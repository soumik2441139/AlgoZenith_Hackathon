"""Module J — Mistake-Aware Personalization Engine.

Consumes historical MistakeRecord items owned by Sagnik's database and translates relevant,
verified patterns into transparent strategy priority boosts while preserving general coverage.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.schemas import (
    MistakeCategory,
    MistakeRecord,
    MistakeStatus,
    PersonalizationSummary,
    ProblemUnderstanding,
    VerificationStatus,
)
from app.strategies.registry import STRATEGY_REGISTRY

# Map suspected_pattern string aliases to normalized MistakeCategory
PATTERN_TO_CATEGORY: dict[str, MistakeCategory] = {
    "zero-initialization": MistakeCategory.INCORRECT_INITIALIZATION,
    "zero_init": MistakeCategory.INCORRECT_INITIALIZATION,
    "incorrect_initialization": MistakeCategory.INCORRECT_INITIALIZATION,
    "overflow": MistakeCategory.INTEGER_OVERFLOW,
    "int32_overflow": MistakeCategory.INTEGER_OVERFLOW,
    "integer_overflow": MistakeCategory.INTEGER_OVERFLOW,
    "unsorted": MistakeCategory.MISSING_SORTING_PREREQUISITE,
    "missing_sorting": MistakeCategory.MISSING_SORTING_PREREQUISITE,
    "missing_sorting_prerequisite": MistakeCategory.MISSING_SORTING_PREREQUISITE,
    "binary_search_boundary": MistakeCategory.BINARY_SEARCH_BOUNDARY,
    "off_by_one": MistakeCategory.OFF_BY_ONE,
    "duplicate_handling": MistakeCategory.DUPLICATE_HANDLING,
    "duplicates": MistakeCategory.DUPLICATE_HANDLING,
    "missing_edge_case": MistakeCategory.MISSING_EDGE_CASE,
    "incorrect_greedy": MistakeCategory.INCORRECT_GREEDY,
    "time_complexity": MistakeCategory.TIME_COMPLEXITY,
}

CATEGORY_TO_STRATEGIES: dict[MistakeCategory, list[str]] = {
    MistakeCategory.INCORRECT_INITIALIZATION: ["array.negative_only", "array.min_size"],
    MistakeCategory.INTEGER_OVERFLOW: ["array.overflow_sum", "array.extreme_values"],
    MistakeCategory.MISSING_SORTING_PREREQUISITE: ["array.unsorted", "array.decreasing"],
    MistakeCategory.BINARY_SEARCH_BOUNDARY: ["search.boundary_positions", "search.missing_target"],
    MistakeCategory.DUPLICATE_HANDLING: ["array.duplicate_heavy", "array.all_equal"],
    MistakeCategory.OFF_BY_ONE: ["array.min_size", "search.boundary_positions"],
    MistakeCategory.MISSING_EDGE_CASE: ["array.min_size", "array.zero_heavy"],
    MistakeCategory.INCORRECT_GREEDY: ["array.alternating_high_low", "array.skewed_values"],
    MistakeCategory.TIME_COMPLEXITY: ["complexity.worst_case", "array.max_size"],
}

REASONING_FOCUS_BY_CATEGORY: dict[MistakeCategory, str] = {
    MistakeCategory.INCORRECT_INITIALIZATION: "Verify accumulator initial values against the full permitted value range (including negative values).",
    MistakeCategory.INTEGER_OVERFLOW: "Estimate maximum intermediate sums/products from formal bounds before choosing 32-bit vs 64-bit integer types.",
    MistakeCategory.MISSING_SORTING_PREREQUISITE: "Check whether order-dependent techniques (such as two pointers) are guaranteed sorted input.",
    MistakeCategory.BINARY_SEARCH_BOUNDARY: "Trace loop invariants on n=1 and boundary positions (index 0, index n-1, absent target).",
    MistakeCategory.DUPLICATE_HANDLING: "Check whether repeated elements change counts, pairs, or tie-breaking behavior.",
    MistakeCategory.TIME_COMPLEXITY: "Compare worst-case operation count against maximum input size and time limit.",
}


@dataclass
class PersonalizationResult:
    category_boosts: dict[MistakeCategory, int] = field(default_factory=dict)
    strategy_boosts: dict[str, int] = field(default_factory=dict)
    extra_strategy_kinds: list[str] = field(default_factory=list)
    summary: PersonalizationSummary = field(default_factory=PersonalizationSummary)


def normalize_mistake_category(record: MistakeRecord) -> MistakeCategory:
    if record.mistake_category is not None and record.mistake_category != MistakeCategory.UNKNOWN:
        return record.mistake_category
    if record.suspected_pattern:
        key = record.suspected_pattern.strip().lower().replace(" ", "_")
        if key in PATTERN_TO_CATEGORY:
            return PATTERN_TO_CATEGORY[key]
    return MistakeCategory.UNKNOWN


def _is_category_compatible(category: MistakeCategory, understanding: ProblemUnderstanding) -> bool:
    """Check whether a historical mistake category is plausible under current problem constraints."""
    if category == MistakeCategory.INCORRECT_INITIALIZATION:
        return understanding.allows_negative_values is not False
    if category == MistakeCategory.INTEGER_OVERFLOW:
        return understanding.overflow_risk_from_constraints is not False
    if category == MistakeCategory.MISSING_SORTING_PREREQUISITE:
        return understanding.guaranteed_sorted is not True
    if category == MistakeCategory.DUPLICATE_HANDLING:
        return understanding.allows_duplicates is not False
    if category == MistakeCategory.TIME_COMPLEXITY:
        return understanding.max_input_size is None or understanding.max_input_size >= 5_000
    if category == MistakeCategory.UNKNOWN:
        return False
    return True


def compute_personalization(
    records: list[MistakeRecord],
    current_submission_id: str,
    understanding: ProblemUnderstanding,
) -> PersonalizationResult:
    """Compute transparent, bounded priority boosts from relevant historical mistakes."""
    result = PersonalizationResult()
    if not records:
        return result

    ignored_same_sub = 0
    ignored_unverified_or_irrelevant = 0
    relevant_count = 0
    boosted_kinds: set[str] = set()
    rationale: list[str] = []
    focus_items: list[str] = []

    seen_report_ids: set[str] = set()

    for rec in records:
        # Distinguish repeated failures from reprocessing the same submission or report
        if rec.submission_id == current_submission_id or rec.report_id in seen_report_ids:
            ignored_same_sub += 1
            continue
        seen_report_ids.add(rec.report_id)

        # Do not reinforce unverified classifications without counterexample evidence
        if (
            rec.classification_status
            in {VerificationStatus.UNVERIFIED_EXPLANATION, VerificationStatus.AI_HYPOTHESIS}
            and not rec.counterexample_ids
        ):
            ignored_unverified_or_irrelevant += 1
            continue

        category = normalize_mistake_category(rec)
        if not _is_category_compatible(category, understanding):
            ignored_unverified_or_irrelevant += 1
            continue

        relevant_count += 1
        # Open mistakes get slightly stronger boost than resolved ones, bounded cleanly
        weight = 6 if rec.status == MistakeStatus.OPEN else 3
        recurrence_bonus = min(6, (rec.recurrence_count - 1) * 2)
        total_cat_boost = min(14, result.category_boosts.get(category, 0) + weight + recurrence_bonus)
        result.category_boosts[category] = total_cat_boost

        for kind in CATEGORY_TO_STRATEGIES.get(category, []):
            if kind in STRATEGY_REGISTRY:
                result.extra_strategy_kinds.append(kind)
                boosted_kinds.add(kind)

        for kind in rec.successful_strategy_kinds:
            if kind in STRATEGY_REGISTRY:
                result.strategy_boosts[kind] = min(10, result.strategy_boosts.get(kind, 0) + 5)
                result.extra_strategy_kinds.append(kind)
                boosted_kinds.add(kind)

        rationale.append(
            f"Prioritized {category.value} strategies based on historical {rec.status.value} mistake "
            f"from problem '{rec.problem_id}' (recurrence={rec.recurrence_count})."
        )
        focus = REASONING_FOCUS_BY_CATEGORY.get(category)
        if focus and focus not in focus_items:
            focus_items.append(focus)

    result.extra_strategy_kinds = list(dict.fromkeys(result.extra_strategy_kinds))
    result.summary = PersonalizationSummary(
        history_records_received=len(records),
        relevant_records_used=relevant_count,
        ignored_same_submission_records=ignored_same_sub,
        ignored_unverified_or_irrelevant_records=ignored_unverified_or_irrelevant,
        boosted_strategy_kinds=sorted(boosted_kinds),
        rationale=rationale[:6],
        recommended_reasoning_focus=focus_items[:4],
    )
    return result
