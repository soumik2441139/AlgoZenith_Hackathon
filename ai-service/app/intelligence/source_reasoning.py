"""Module B — Lightweight deterministic C++17 Source-Code Reasoning Engine.

Performs static lexical/structural inspection without compiling or executing submitted code.
Explicitly reports uncertainty rather than claiming complete semantic understanding.
"""

from __future__ import annotations

import re

from app.schemas import SourceAnalysis


def strip_cpp_comments(source: str) -> str:
    """Remove // and /* */ comments while preserving line count for safe static inspection."""
    def _replace_block(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n")

    no_block = re.sub(r"/\*.*?\*/", _replace_block, source, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", no_block)


def analyze_cpp_source(source: str) -> SourceAnalysis:
    """Extract structural observations from C++17 source code without execution."""
    cleaned = strip_cpp_comments(source)

    control_flow: list[str] = []
    for kw, label in (
        (r"\bfor\s*\(", "for-loop"),
        (r"\bwhile\s*\(", "while-loop"),
        (r"\bif\s*\(", "conditional-branch"),
        (r"\bswitch\s*\(", "switch-statement"),
    ):
        if re.search(kw, cleaned):
            control_flow.append(label)

    data_structures: list[str] = []
    ds_patterns = (
        (r"\bvector\s*<", "std::vector"),
        (r"\bunordered_map\s*<", "std::unordered_map"),
        (r"\bmap\s*<", "std::map"),
        (r"\bunordered_set\s*<", "std::unordered_set"),
        (r"\bset\s*<", "std::set"),
        (r"\bpriority_queue\s*<", "std::priority_queue"),
        (r"\bstack\s*<", "std::stack"),
        (r"\bqueue\s*<", "std::queue"),
        (r"\bstring\b", "std::string"),
    )
    for pat, label in ds_patterns:
        if re.search(pat, cleaned):
            data_structures.append(label)

    arithmetic_types: list[str] = []
    if re.search(r"\b(long\s+long|int64_t|uint64_t)\b", cleaned):
        arithmetic_types.append("64-bit integer (long long / int64_t)")
    if re.search(r"\bint\b", cleaned):
        arithmetic_types.append("32-bit integer (int)")
    if re.search(r"\b(double|float|long\s+double)\b", cleaned):
        arithmetic_types.append("floating-point")

    uses_sorting = bool(re.search(r"\b(std::)?sort\s*\(", cleaned))

    # Two-pointer heuristic: l/left and r/right moved inside a while(l < r) or while(l <= r)
    uses_two_pointers = bool(
        re.search(r"\bwhile\s*\(\s*(l|left|i)\s*<=?\s*(r|right|j)\s*\)", cleaned)
        and re.search(r"(\+\+|--)(\s*)(l|left|r|right|i|j)|(l|left|r|right|i|j)(\s*)(\+\+|--)", cleaned)
    )

    # Binary search heuristic: mid computation + narrowing bounds
    uses_binary_search = bool(
        re.search(r"\bmid\b", cleaned)
        and re.search(r"(/\s*2|>>\s*1)", cleaned)
        and re.search(r"\bwhile\s*\(", cleaned)
    ) or bool(re.search(r"\b(lower_bound|upper_bound|binary_search)\s*\(", cleaned))

    # Recursion heuristic: non-main function calling itself
    uses_recursion = False
    for m in re.finditer(r"\b(?:int|long\s+long|void|bool|auto)\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\([^)]*\)\s*\{", cleaned):
        fn_name = m.group(1)
        if fn_name != "main":
            body_after = cleaned[m.end() :]
            if re.search(rf"\b{re.escape(fn_name)}\s*\(", body_after):
                uses_recursion = True
                break

    # Initialization observations
    init_obs: list[str] = []
    if re.search(r"\b(?:int|long\s+long|auto)\s+(?:[a-zA-Z0-9_,\s]*\b)?(m|mx|max_val|maxi|ans|best|res)\s*=\s*0\b", cleaned):
        init_obs.append("Accumulator/extremum variable initialized to literal 0.")
    if re.search(r"\b(INT_MIN|LLONG_MIN|numeric_limits\s*<[^>]+>::lowest|numeric_limits\s*<[^>]+>::min)\b", cleaned):
        init_obs.append("Uses standard numeric minimum bound for initialization.")
    if re.search(r"\b(?:m|mx|max_val|ans|best)\s*=\s*[a-zA-Z_][a-zA-Z0-9_]*\s*\[\s*0\s*\]", cleaned):
        init_obs.append("Initializes answer from first array element (requires non-empty input).")

    # Complexity hint (count nested loop depth crudely)
    loop_count = len(re.findall(r"\b(for|while)\s*\(", cleaned))
    nested_loop = bool(re.search(r"\bfor\s*\([^)]*\)[^{]*\{[^{}]*\bfor\s*\(", cleaned, flags=re.DOTALL))
    if uses_binary_search and not nested_loop:
        complexity_hint = "Likely O(log n) search (plus O(n) input reading)"
    elif nested_loop:
        complexity_hint = "Contains nested loops; potentially O(n^2) or higher"
    elif uses_sorting:
        complexity_hint = "Uses std::sort; likely O(n log n)"
    elif loop_count >= 1:
        complexity_hint = "Linear-style loop structure; likely O(n)"
    else:
        complexity_hint = "unknown"

    # Likely algorithmic approach
    if uses_binary_search:
        likely_approach = "Binary search over index/value range"
    elif uses_two_pointers:
        likely_approach = (
            "Sort + two-pointer scan" if uses_sorting else "Two-pointer scan without explicit sorting"
        )
    elif "std::unordered_set" in data_structures or "std::set" in data_structures:
        likely_approach = "Set-based deduplication or membership lookup"
    elif "std::unordered_map" in data_structures or "std::map" in data_structures:
        likely_approach = "Hash-map / ordered-map lookup or frequency counting"
    elif nested_loop:
        likely_approach = "Nested-loop brute-force pair/subarray scan"
    elif uses_recursion:
        likely_approach = "Recursive traversal or divide-and-conquer"
    elif loop_count >= 1:
        likely_approach = "Single-pass linear scan / accumulation"
    else:
        likely_approach = "Direct/unknown C++17 routine"

    preconditions: list[str] = []
    if uses_two_pointers and not uses_sorting:
        preconditions.append("Two-pointer pointer movement typically assumes sorted input.")
    if uses_binary_search:
        preconditions.append("Binary search requires a monotonic predicate / sorted input.")
    if "Initializes answer from first array element" in " ".join(init_obs):
        preconditions.append("Indexing element 0 assumes input size >= 1.")

    return SourceAnalysis(
        likely_algorithmic_approach=likely_approach,
        control_flow_structures=control_flow,
        data_structures_used=data_structures,
        initialization_observations=init_obs,
        arithmetic_types_used=arithmetic_types,
        uses_sorting=uses_sorting,
        uses_two_pointers=uses_two_pointers,
        uses_binary_search=uses_binary_search,
        uses_recursion=uses_recursion,
        potential_complexity_hint=complexity_hint,
        assumed_preconditions=preconditions,
        uncertainty_notes=[
            "Static lexical inspection does not compile or execute C++17 code; findings are hypotheses until verified by the validation engine."
        ],
    )
