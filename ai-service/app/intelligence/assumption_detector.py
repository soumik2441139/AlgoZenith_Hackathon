"""Module C — Constraint-Aware Algorithmic Assumption Detection Engine.

Detects candidate assumptions ONLY when both code observations and formal problem constraints
support a plausible failure hypothesis. Never fabricates line numbers.
"""

from __future__ import annotations

import re

from app.intelligence.source_reasoning import strip_cpp_comments
from app.schemas import (
    Assumption,
    MistakeCategory,
    ProblemSpec,
    ProblemUnderstanding,
    SourceAnalysis,
    SourceLocation,
    VerificationStatus,
)


def _find_line(source: str, pattern: str) -> SourceLocation | None:
    """Locate the first matching non-comment line in the original source."""
    cleaned_lines = strip_cpp_comments(source).splitlines()
    orig_lines = source.splitlines()
    regex = re.compile(pattern)
    for idx, line in enumerate(cleaned_lines):
        if regex.search(line) and idx < len(orig_lines):
            excerpt = orig_lines[idx].strip()[:280]
            if excerpt:
                return SourceLocation(line_number=idx + 1, excerpt=excerpt)
    return None


def detect_assumptions(
    problem: ProblemSpec,
    source: str,
    understanding: ProblemUnderstanding,
    source_analysis: SourceAnalysis,
) -> list[Assumption]:
    """Detect constraint-grounded suspected assumptions in C++17 candidate code."""
    cleaned = strip_cpp_comments(source)
    assumptions: list[Assumption] = []
    text = f"{problem.title} {problem.statement}".lower()

    # 1. Zero-initialization of maximum / extremum when negative values are allowed
    zero_init_pat = r"\b(?:int|long\s+long|auto)\s+(?:[a-zA-Z0-9_,\s]*\b)?(m|mx|max_val|maxi|ans|best|res)\s*=\s*0\b"
    if (
        understanding.allows_negative_values is True
        and re.search(zero_init_pat, cleaned)
        and re.search(r">\s*(m|mx|max_val|maxi|ans|best|res)|\bmax\s*\(", cleaned)
        and not re.search(r"\b(INT_MIN|LLONG_MIN|numeric_limits)\b", cleaned)
    ):
        assumptions.append(
            Assumption(
                assumption_id="asm-zero-init-nonnegative",
                mistake_category=MistakeCategory.INCORRECT_INITIALIZATION,
                description="Candidate initializes the tracked maximum/result to 0, implicitly assuming at least one non-negative answer.",
                code_location=_find_line(source, zero_init_pat),
                problem_property=f"allows_negative_values=True (min_element_value={understanding.min_element_value})",
                why_invalid="If all input values are strictly negative, comparing against 0 keeps the result stuck at 0 instead of returning the largest negative element.",
                suggested_strategy_kind="array.negative_only",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
                supporting_observations=[
                    "Literal 0 initialization on extremum/result variable.",
                    "Formal input_schema allows negative element values.",
                ],
            )
        )

    # 2. 32-bit integer overflow: identifier-agnostic check on declared 32-bit `int` variables
    # that are mutated via +=, *=, or self-addition/multiplication (ignores unrelated 64-bit variables).
    int32_vars: set[str] = set()
    for decl_match in re.finditer(r"(?<!long\s)\bint\s+([^;()\n]+);", cleaned):
        decl_body = decl_match.group(1)
        for part in decl_body.split(","):
            name_m = re.match(r"\s*([a-zA-Z_][a-zA-Z0-9_]*)\b", part)
            if name_m and name_m.group(1) not in {"main", "n", "m", "i", "j", "k", "l", "r"}:
                int32_vars.add(name_m.group(1))

    overflowing_32bit_var: str | None = None
    for var in sorted(int32_vars):
        if re.search(
            rf"\b{re.escape(var)}\s*(?:\+=|\*=|=\s*{re.escape(var)}\s*[+*])",
            cleaned,
        ):
            overflowing_32bit_var = var
            break

    if understanding.overflow_risk_from_constraints is True and overflowing_32bit_var is not None:
        assumptions.append(
            Assumption(
                assumption_id="asm-int32-overflow",
                mistake_category=MistakeCategory.INTEGER_OVERFLOW,
                description=f"Candidate accumulates into 32-bit signed `int` variable `{overflowing_32bit_var}`, assuming intermediate and final totals stay within 32-bit bounds.",
                code_location=_find_line(source, rf"\b{re.escape(overflowing_32bit_var)}\s*(?:\+=|\*=|=)"),
                problem_property=(
                    f"overflow_risk_from_constraints=True "
                    f"(max_n={understanding.max_input_size}, max_val={understanding.max_element_value})"
                ),
                why_invalid="Under the formal input bounds, cumulative sums or products can exceed 2,147,483,647, causing signed integer overflow (undefined behavior in C++).",
                suggested_strategy_kind="array.overflow_sum",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
                supporting_observations=[
                    f"32-bit `int` variable `{overflowing_32bit_var}` is accumulated via += / *= / self-addition.",
                    "Formal bounds permit totals exceeding 2^31 - 1.",
                ],
            )
        )

    # 3. Missing sorting prerequisite for two-pointer technique on unsorted input
    if (
        source_analysis.uses_two_pointers
        and not source_analysis.uses_sorting
        and understanding.guaranteed_sorted is False
    ):
        assumptions.append(
            Assumption(
                assumption_id="asm-two-pointers-unsorted",
                mistake_category=MistakeCategory.MISSING_SORTING_PREREQUISITE,
                description="Candidate applies a two-pointer inward scan without sorting, implicitly assuming the input array is already sorted.",
                code_location=_find_line(source, r"\bwhile\s*\(\s*(l|left|i)\s*<=?\s*(r|right|j)\s*\)"),
                problem_property="guaranteed_sorted=False",
                why_invalid="Moving left/right pointers based on comparison with a target discards valid pairs when the input order is arbitrary.",
                suggested_strategy_kind="array.unsorted",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
                supporting_observations=[
                    "Detected two-pointer loop without std::sort.",
                    "Problem specification does not guarantee sorted input.",
                ],
            )
        )

    # 4. Binary search boundary / termination weakness (identifier-agnostic midpoint variable)
    if source_analysis.uses_binary_search:
        strict_while = re.search(r"\bwhile\s*\(\s*(l|lo|low|left)\s*<\s*(r|hi|high|right)\s*\)", cleaned)
        bad_mid_update = re.search(
            r"\b(l|lo|low|left)\s*=\s*(m|mid|md)\s*;|\b(r|hi|high|right)\s*=\s*(m|mid|md)\s*;", cleaned
        )
        init_r_n_minus_1 = re.search(r"\b(r|hi|high|right)\s*=\s*n\s*-\s*1\b", cleaned)
        if strict_while and (init_r_n_minus_1 or bad_mid_update):
            assumptions.append(
                Assumption(
                    assumption_id="asm-binary-search-boundary",
                    mistake_category=MistakeCategory.BINARY_SEARCH_BOUNDARY,
                    description="Candidate uses a strict `l < r` loop with inclusive right bound `n - 1` or non-shrinking mid update, which may skip the last/single element or loop.",
                    code_location=_find_line(source, r"\bwhile\s*\(\s*(l|lo|low|left)\s*<\s*(r|hi|high|right)\s*\)"),
                    problem_property=f"min_input_size={understanding.min_input_size}, binary search boundary semantics",
                    why_invalid="When `l == r` (e.g., single-element array or target at index 0 or n-1), a strict `l < r` loop terminates without checking `a[l]`.",
                    suggested_strategy_kind="search.boundary_positions",
                    verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
                    supporting_observations=[
                        "Detected `while (l < r)` combined with inclusive bound or `mid` assignment.",
                    ],
                )
            )
        elif re.search(r"\b(l|lo|low|left)\s*\+\s*(r|hi|high|right)\b", cleaned) and understanding.max_input_size and understanding.max_input_size > 1_000_000_000:
            assumptions.append(
                Assumption(
                    assumption_id="asm-binary-search-mid-overflow",
                    mistake_category=MistakeCategory.INTEGER_OVERFLOW,
                    description="Midpoint computation `(l + r) / 2` may overflow 32-bit signed integers for large ranges.",
                    code_location=_find_line(source, r"\b(l|lo|low|left)\s*\+\s*(r|hi|high|right)\b"),
                    problem_property=f"max_input_size={understanding.max_input_size}",
                    why_invalid="`l + r` can exceed INT32_MAX when both bounds are large.",
                    suggested_strategy_kind="search.boundary_positions",
                    verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
                    supporting_observations=["Detected `l + r` midpoint pattern."],
                )
            )

    # 5. Duplicate-handling / uniqueness assumption (e.g., using set when counting pairs/occurrences)
    uses_set = "std::unordered_set" in source_analysis.data_structures_used or "std::set" in source_analysis.data_structures_used
    uses_map = "std::unordered_map" in source_analysis.data_structures_used or "std::map" in source_analysis.data_structures_used
    if (
        understanding.allows_duplicates is True
        and uses_set
        and not uses_map
        and any(w in text for w in ("count", "pair", "frequency", "subarray", "occurrences", "how many"))
    ):
        assumptions.append(
            Assumption(
                assumption_id="asm-duplicate-set-collapse",
                mistake_category=MistakeCategory.DUPLICATE_HANDLING,
                description="Candidate stores elements in a set without tracking multiplicity, implicitly assuming array elements are distinct.",
                code_location=_find_line(source, r"\b(unordered_)?set\s*<"),
                problem_property="allows_duplicates=True",
                why_invalid="A set collapses duplicate values into a single entry, undercounting pairs or occurrences when repeated elements exist.",
                suggested_strategy_kind="array.duplicate_heavy",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
                supporting_observations=[
                    "Uses std::set / std::unordered_set on a counting problem without frequency counts.",
                    "Formal schema permits duplicate elements.",
                ],
            )
        )

    # 6. Quadratic complexity risk when max_input_size is large
    if (
        "nested loops" in source_analysis.potential_complexity_hint.lower()
        and understanding.max_input_size is not None
        and understanding.max_input_size >= 50_000
    ):
        assumptions.append(
            Assumption(
                assumption_id="asm-quadratic-complexity",
                mistake_category=MistakeCategory.TIME_COMPLEXITY,
                description="Candidate uses nested loops, implicitly assuming input size stays small enough for quadratic time.",
                code_location=_find_line(source, r"\b(?:for|while)\s*\("),
                problem_property=f"max_input_size={understanding.max_input_size}, time_ms={problem.limits.time_ms}",
                why_invalid=f"With n up to {understanding.max_input_size}, O(n^2) operations will likely exceed the {problem.limits.time_ms} ms time limit.",
                suggested_strategy_kind="complexity.worst_case",
                verification_status=VerificationStatus.SUSPECTED_WEAKNESS,
                supporting_observations=[
                    "Nested loop structure detected.",
                    f"Maximum input size is {understanding.max_input_size}.",
                ],
            )
        )

    return assumptions
