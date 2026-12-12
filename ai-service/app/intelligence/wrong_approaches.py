"""Module D — Wrong-Approach Modeling Engine.

Models distinct, representative incorrect solution approaches for a problem (for both
Programmer Mode and Problem Setter Mode) strictly respecting formal constraints.
"""

from __future__ import annotations

from app.schemas import (
    MistakeCategory,
    ProblemSpec,
    ProblemUnderstanding,
    VerificationStatus,
    WrongApproach,
)


def model_wrong_approaches_deterministic(
    problem: ProblemSpec,
    understanding: ProblemUnderstanding,
    max_approaches: int = 5,
) -> list[WrongApproach]:
    """Generate distinct likely wrong approaches grounded in formal problem constraints."""
    text = f"{problem.title} {problem.statement}".lower()
    approaches: list[WrongApproach] = []

    if understanding.allows_negative_values is True:
        approaches.append(
            WrongApproach(
                approach_id="wa-zero-init",
                mistake_category=MistakeCategory.INCORRECT_INITIALIZATION,
                description="Initializing the answer/extremum accumulator to 0 instead of the first element or numeric minimum.",
                underlying_assumption="All valid inputs contain at least one non-negative value.",
                why_programmers_choose_it="Habitual `int ans = 0;` initialization works on positive-only sample inputs.",
                exposing_input_characteristics="Strictly negative arrays, including single-element negative inputs.",
                recommended_strategy_kinds=["array.negative_only", "array.min_size"],
                expected_failure_behavior="Outputs 0 instead of the true negative answer.",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
            )
        )

    if understanding.overflow_risk_from_constraints is True:
        approaches.append(
            WrongApproach(
                approach_id="wa-int32-overflow",
                mistake_category=MistakeCategory.INTEGER_OVERFLOW,
                description="Accumulating sums, counts, or products in 32-bit signed `int` instead of 64-bit `long long`.",
                underlying_assumption="Intermediate and final arithmetic results fit within 2^31 - 1.",
                why_programmers_choose_it="Small sample test cases never exceed 32-bit integer limits.",
                exposing_input_characteristics="Arrays of large values near the upper/lower element bounds.",
                recommended_strategy_kinds=["array.overflow_sum", "array.extreme_values"],
                expected_failure_behavior="Wrap-around / incorrect negative or truncated result due to signed overflow.",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
            )
        )

    if understanding.guaranteed_sorted is False and any(
        w in text for w in ("two sum", "pair", "target", "sum", "search")
    ):
        approaches.append(
            WrongApproach(
                approach_id="wa-unsorted-two-pointers",
                mistake_category=MistakeCategory.MISSING_SORTING_PREREQUISITE,
                description="Applying an inward two-pointer scan directly on the input without sorting (or losing original indices after sorting).",
                underlying_assumption="Input array is already sorted in non-decreasing order.",
                why_programmers_choose_it="Two-pointer template is well known for Two Sum on sorted arrays and passes sorted samples.",
                exposing_input_characteristics="Unsorted arrays where the valid pair requires moving a pointer in the non-monotonic direction.",
                recommended_strategy_kinds=["array.unsorted", "array.decreasing"],
                expected_failure_behavior="Misses an existing valid pair or returns wrong indices.",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
            )
        )

    if any(w in text for w in ("binary search", "sorted", "index", "target", "find")):
        approaches.append(
            WrongApproach(
                approach_id="wa-binary-search-boundary",
                mistake_category=MistakeCategory.BINARY_SEARCH_BOUNDARY,
                description="Using `while (l < r)` with `r = n - 1` or incorrect midpoint update, missing boundary indices or looping.",
                underlying_assumption="Target lies strictly inside the array and `l == r` never needs inspection.",
                why_programmers_choose_it="Off-by-one boundary confusion between half-open `[l, r)` and closed `[l, r]` intervals.",
                exposing_input_characteristics="Single-element arrays, target at index 0 or n-1, and missing targets.",
                recommended_strategy_kinds=["search.boundary_positions", "search.missing_target", "array.min_size"],
                expected_failure_behavior="Returns -1 / not-found for a present boundary target, or times out.",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
            )
        )

    if understanding.allows_duplicates is True:
        approaches.append(
            WrongApproach(
                approach_id="wa-duplicate-collapse",
                mistake_category=MistakeCategory.DUPLICATE_HANDLING,
                description="Using a set or strict inequality (`<` instead of `<=`) that ignores duplicate occurrences.",
                underlying_assumption="All elements in the input are distinct.",
                why_programmers_choose_it="Set lookups are concise and samples often contain distinct elements.",
                exposing_input_characteristics="Duplicate-heavy or all-equal arrays.",
                recommended_strategy_kinds=["array.duplicate_heavy", "array.all_equal"],
                expected_failure_behavior="Undercounts valid pairs/subarrays or returns an incorrect index.",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
            )
        )

    if understanding.max_input_size is not None and understanding.max_input_size >= 50_000:
        approaches.append(
            WrongApproach(
                approach_id="wa-quadratic-bruteforce",
                mistake_category=MistakeCategory.TIME_COMPLEXITY,
                description="Brute-force O(n^2) nested loops that pass small samples but fail under maximum input constraints.",
                underlying_assumption="Input size n remains small enough for quadratic evaluation.",
                why_programmers_choose_it="Direct translation of the problem definition without algorithmic optimization.",
                exposing_input_characteristics=f"Near-maximum size inputs (n up to {understanding.max_input_size}).",
                recommended_strategy_kinds=["complexity.worst_case", "array.max_size"],
                expected_failure_behavior="Exceeds the configured execution time limit (TLE).",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
            )
        )

    # Always include minimum-size boundary modeling if space remains
    if len(approaches) < max_approaches:
        approaches.append(
            WrongApproach(
                approach_id="wa-min-size-edge",
                mistake_category=MistakeCategory.MISSING_EDGE_CASE,
                description="Indexing a[1] or assuming at least two elements exist without checking minimum input size.",
                underlying_assumption="Input always contains multiple elements.",
                why_programmers_choose_it="Samples typically use 3 to 5 elements.",
                exposing_input_characteristics=f"Minimum permitted size (n = {understanding.min_input_size or 1}).",
                recommended_strategy_kinds=["array.min_size"],
                expected_failure_behavior="Out-of-bounds access (runtime error) or wrong boundary output.",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
            )
        )

    return approaches[:max_approaches]
