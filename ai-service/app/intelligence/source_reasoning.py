"""Module B — Lightweight deterministic C++17 Source-Code Reasoning Engine.

Performs static lexical/structural inspection without compiling or executing submitted code.
Explicitly reports uncertainty rather than claiming complete semantic understanding.
"""

from __future__ import annotations

import re
from bisect import bisect_left

from app.schemas import SourceAnalysis


def strip_cpp_comments(source: str) -> str:
    """Strip comments after C++ line splicing, retaining literal token boundaries.

    Raw-string contents retain physical splices. Only the analysis copy is changed.
    """
    original_source = source
    positions: list[int] = []
    characters: list[str] = []
    position = 0
    while position < len(source):
        splice = re.match(r"\\\r?\n", source[position:position + 3])
        if splice:
            position += len(splice.group())
            continue
        positions.append(position)
        characters.append(source[position])
        position += 1
    source = "".join(characters)
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        # Raw string literal: R"delim(...)delim"
        if ch == "R" and i + 1 < n and source[i + 1] == '"':
            j = i + 2
            while j < n and source[j] != "(" and source[j] not in " \t\r\n()\\":
                j += 1
            if j < n and source[j] == "(":
                delim = source[i + 2 : j]
                end_marker = ")" + delim + '"'
                end_idx = original_source.find(end_marker, positions[j] + 1)
                if end_idx != -1:
                    original_end = end_idx + len(end_marker)
                    out.append(original_source[positions[i]:original_end])
                    i = bisect_left(positions, original_end)
                    continue
        # Apostrophes inside preprocessing numbers are digit separators.
        if ch.isdigit() or (ch == "." and i + 1 < n and source[i + 1].isdigit()):
            start = i
            i += 1
            while i < n and (
                source[i].isalnum() or source[i] in "_.'"
                or (source[i] in "+-" and source[i - 1] in "eEpP")
            ):
                i += 1
            out.append(source[start:i])
            continue
        # Normal string or char literal
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = source[i]
                out.append(c)
                i += 1
                if c == "\\" and i < n:
                    out.append(source[i])
                    i += 1
                elif c == quote:
                    break
            continue
        # Line comment //
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        # Block comment /* ... */ — replace with single space (+ preserved newlines) to avoid merging tokens
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            end_idx = source.find("*/", i + 2)
            if end_idx == -1:
                newlines = source[i:].count("\n")
                out.append("\n" * newlines if newlines else " ")
                break
            comment_text = source[i : end_idx + 2]
            newlines = comment_text.count("\n")
            out.append("\n" * newlines if newlines else " ")
            i = end_idx + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _has_nested_loops(cleaned: str) -> bool:
    """Brace-depth-aware detector for nested for/while loops (including mixed for+while)."""
    # Remove string/char literals so braces/keywords inside strings don't confuse brace depth
    no_strings = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', '""', cleaned)
    # A loop can have another loop as an unbraced body. Balance the header
    # parentheses before inspecting its body (for headers contain semicolons).
    for header in re.finditer(r"\b(?:for|while)\s*\(", no_strings):
        depth = 1
        end = header.end()
        while end < len(no_strings) and depth:
            if no_strings[end] == "(":
                depth += 1
            elif no_strings[end] == ")":
                depth -= 1
            end += 1
        if depth == 0 and re.match(r"\s*(?:for|while)\s*\(", no_strings[end:]):
            return True
    token_re = re.compile(r"\b(?:for|while)\s*\(|\{|\}")
    brace_depth = 0
    loop_depths: list[int] = []
    pending_loop = False
    for m in token_re.finditer(no_strings):
        tok = m.group(0)
        if tok == "{":
            brace_depth += 1
            if pending_loop:
                if loop_depths:
                    return True
                loop_depths.append(brace_depth)
                pending_loop = False
        elif tok == "}":
            while loop_depths and loop_depths[-1] >= brace_depth:
                loop_depths.pop()
            brace_depth = max(0, brace_depth - 1)
        else:
            # Encountered `for (` or `while (`
            if loop_depths:
                return True
            pending_loop = True
    return False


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

    # Binary search heuristic: identifier-agnostic midpoint computation inside a while loop + bound narrowing
    has_midpoint_calc = bool(
        re.search(
            r"\b(?:int|long\s+long|size_t|auto)?\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*[^;\n]*(?:/\s*2|>>\s*1)",
            cleaned,
        )
    )
    uses_binary_search = bool(
        has_midpoint_calc and re.search(r"\bwhile\s*\(", cleaned)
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

    # Complexity hint (brace-depth-aware nested loop detector covering for, while, and mixed loops)
    loop_count = len(re.findall(r"\b(for|while)\s*\(", cleaned))
    nested_loop = _has_nested_loops(cleaned)
    if uses_binary_search and not nested_loop:
        complexity_hint = "Likely O(log n) search (plus O(n) input reading)"
    elif nested_loop:
        complexity_hint = "Contains nested loops; potentially O(n^2) or higher"
    elif uses_sorting:
        complexity_hint = "Uses std::sort; likely O(n log n)"
    elif loop_count > 1:
        complexity_hint = "Multiple loops; overall complexity is not established by lexical inspection"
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
    elif loop_count > 1:
        likely_approach = "Multiple-loop routine; nesting and complexity are not established"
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
