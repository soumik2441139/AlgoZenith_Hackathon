"""Module A — Problem Understanding Engine.

Treats the formal input_schema as authoritative, detects statement-vs-schema inconsistencies,
and explicitly reports unknown properties instead of inventing constraints.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from app.schemas import MistakeCategory, ProblemSpec, ProblemUnderstanding

INT32_MAX = 2_147_483_647
INT32_MIN = -2_147_483_648


def _extract_array_and_size_bounds(schema: dict[str, Any]) -> dict[str, Any]:
    """Traverse JSON Schema properties to extract formal numeric and array bounds."""
    bounds: dict[str, Any] = {
        "min_size": None,
        "max_size": None,
        "min_val": None,
        "max_val": None,
        "unique_items": None,
        "sorted_hint": None,
        "has_target": False,
    }
    props = schema.get("properties")
    if not isinstance(props, dict):
        return bounds

    for name, prop in props.items():
        if not isinstance(prop, dict):
            continue
        lname = name.lower()
        ptype = prop.get("type")

        if lname in {"n", "length", "size", "len"} and ptype == "integer":
            if isinstance(prop.get("minimum"), int):
                bounds["min_size"] = prop["minimum"]
            if isinstance(prop.get("maximum"), int):
                bounds["max_size"] = prop["maximum"]

        if lname in {"target", "k", "x", "query", "key"}:
            bounds["has_target"] = True

        if ptype == "array":
            if isinstance(prop.get("minItems"), int):
                bounds["min_size"] = (
                    prop["minItems"]
                    if bounds["min_size"] is None
                    else max(bounds["min_size"], prop["minItems"])
                )
            if isinstance(prop.get("maxItems"), int):
                bounds["max_size"] = (
                    prop["maxItems"]
                    if bounds["max_size"] is None
                    else min(bounds["max_size"], prop["maxItems"])
                )
            if isinstance(prop.get("uniqueItems"), bool):
                bounds["unique_items"] = prop["uniqueItems"]
            if isinstance(prop.get("x-sorted"), bool):
                bounds["sorted_hint"] = prop["x-sorted"]

            items = prop.get("items")
            if isinstance(items, dict):
                if isinstance(items.get("minimum"), int):
                    bounds["min_val"] = items["minimum"]
                if isinstance(items.get("maximum"), int):
                    bounds["max_val"] = items["maximum"]

    return bounds


def understand_problem(problem: ProblemSpec) -> ProblemUnderstanding:
    """Analyze ProblemSpec deterministically, prioritizing formal constraints over prose."""
    text = f"{problem.title}\n{problem.statement}\n{problem.input_format}\n{problem.output_format}".lower()
    bounds = _extract_array_and_size_bounds(problem.input_schema)

    min_size: int | None = bounds["min_size"]
    max_size: int | None = bounds["max_size"]
    min_val: int | None = bounds["min_val"]
    max_val: int | None = bounds["max_val"]

    inconsistencies: list[str] = []
    unknowns: list[str] = []
    characteristics: list[str] = []
    boundaries: list[str] = []

    # 1. Negative values (formal schema is authoritative)
    allows_negative: bool | Literal["unknown"] = "unknown"
    if min_val is not None:
        allows_negative = min_val < 0
        if allows_negative and re.search(r"\b(positive\s+integers?\s+only|strictly\s+positive|non-negative\s+only)\b", text):
            inconsistencies.append(
                f"Statement prose mentions positive/non-negative values, but formal input_schema permits minimum={min_val}."
            )
        if not allows_negative and re.search(r"\bmay\s+be\s+negative\b", text):
            inconsistencies.append(
                f"Statement prose mentions negative values, but formal input_schema enforces minimum={min_val}."
            )
    else:
        unknowns.append("Element value lower bound is not specified in formal input_schema.")

    # 2. Empty input
    allows_empty: bool | Literal["unknown"] = "unknown"
    if min_size is not None:
        allows_empty = min_size == 0
        boundaries.append(f"Minimum input size n = {min_size}")
        if allows_empty and "nonempty" in text.replace("-", ""):
            inconsistencies.append(
                "Statement describes nonempty input, but formal input_schema allows size 0."
            )
    else:
        unknowns.append("Minimum input size is not specified in formal input_schema.")

    if max_size is not None:
        boundaries.append(f"Maximum input size n = {max_size}")
    else:
        unknowns.append("Maximum input size is not specified in formal input_schema.")

    # 3. Duplicates
    allows_duplicates: bool | Literal["unknown"] = "unknown"
    if bounds["unique_items"] is True:
        allows_duplicates = False
        characteristics.append("Elements are formally constrained to be distinct (uniqueItems=true).")
    elif bounds["unique_items"] is False:
        allows_duplicates = True
        characteristics.append("Duplicate elements are explicitly permitted.")
    elif re.search(r"\b(distinct|unique)\s+(integers?|elements?|values?)\b", text):
        allows_duplicates = False
        characteristics.append("Statement specifies distinct elements (not formally encoded as uniqueItems).")
    elif min_val is not None and max_val is not None:
        # Without uniqueItems=true, duplicates are typically permitted in competitive programming arrays
        allows_duplicates = True
        characteristics.append("Duplicate elements are not prohibited by formal schema.")
    else:
        unknowns.append("Whether duplicate elements are permitted is unspecified.")

    # 4. Sortedness (check negation phrases BEFORE positive sorted phrases!)
    guaranteed_sorted: bool | Literal["unknown"] = "unknown"
    if bounds["sorted_hint"] is True:
        guaranteed_sorted = True
        characteristics.append("Input sequence is formally marked sorted (x-sorted=true).")
    elif bounds["sorted_hint"] is False:
        guaranteed_sorted = False
        characteristics.append("Input sequence is formally marked not guaranteed sorted.")
    elif re.search(
        r"\b(unsorted|arbitrary\s+order|not\s+necessarily\s+sorted|not\s+guaranteed\s+(?:to\s+be\s+)?sorted|may\s+not\s+be\s+sorted|need\s+not\s+be\s+sorted)\b",
        text,
    ):
        guaranteed_sorted = False
        characteristics.append("Input is explicitly not guaranteed to be sorted.")
    elif re.search(r"\b(sorted|non-decreasing|ascending\s+order|monotonically\s+increasing)\b", text):
        guaranteed_sorted = True
        characteristics.append("Statement indicates sorted/non-decreasing input.")
    else:
        props_obj = problem.input_schema.get("properties")
        has_values_prop = isinstance(props_obj, dict) and "values" in props_obj
        guaranteed_sorted = False if ("array" in problem.parser_id or has_values_prop) else "unknown"
        if guaranteed_sorted == "unknown":
            unknowns.append("Whether input is guaranteed sorted is unspecified.")

    # 5. Overflow risk based on formal constraints
    overflow_risk: bool | Literal["unknown"] = "unknown"
    if max_size is not None and (max_val is not None or min_val is not None):
        max_abs = max(abs(max_val or 0), abs(min_val or 0))
        max_possible_sum = max_size * max_abs
        overflow_risk = (
            max_possible_sum > INT32_MAX
            or max_abs > INT32_MAX
            or (max_abs * max_abs > INT32_MAX and any(k in text for k in ("product", "multiply", "square")))
        )
        if overflow_risk:
            boundaries.append(
                f"Aggregate magnitude up to ~{max_possible_sum} exceeds 32-bit signed int limit ({INT32_MAX})."
            )
    else:
        unknowns.append("Overflow risk cannot be bounded without formal size and value limits.")

    if min_val is not None and max_val is not None:
        boundaries.append(f"Element value range: [{min_val}, {max_val}]")

    # 6. Complexity expectation heuristic
    complexity_req = "unknown"
    if max_size is not None:
        if max_size >= 100_000:
            complexity_req = "O(n) or O(n log n) expected for n up to " + str(max_size)
        elif max_size >= 5_000:
            complexity_req = "O(n log n) or fast O(n^2) depending on time limit"
        else:
            complexity_req = f"O(n^2) or better likely fits n <= {max_size}"

    # 7. Common failure categories relevant to this problem
    common_failures: list[MistakeCategory] = [MistakeCategory.MISSING_EDGE_CASE]
    if allows_negative is True:
        common_failures.append(MistakeCategory.INCORRECT_INITIALIZATION)
    if overflow_risk is True:
        common_failures.append(MistakeCategory.INTEGER_OVERFLOW)
    if guaranteed_sorted is False and any(w in text for w in ("pair", "two sum", "sum to", "search", "target")):
        common_failures.append(MistakeCategory.MISSING_SORTING_PREREQUISITE)
    if any(w in text for w in ("binary search", "sorted", "index of", "lower bound", "upper bound")) or bounds["has_target"]:
        common_failures.append(MistakeCategory.BINARY_SEARCH_BOUNDARY)
    if allows_duplicates is True and any(w in text for w in ("count", "pair", "subarray", "distinct", "frequency", "duplicate")):
        common_failures.append(MistakeCategory.DUPLICATE_HANDLING)
    if max_size is not None and max_size >= 50_000:
        common_failures.append(MistakeCategory.TIME_COMPLEXITY)

    if problem.comparator.value == "tokens":
        characteristics.append("Whitespace-insensitive token comparison.")
    else:
        characteristics.append("Exact output string comparison.")

    return ProblemUnderstanding(
        computational_objective=f"{problem.title}: {problem.statement.splitlines()[0][:240]}",
        input_characteristics=characteristics,
        output_requirements=problem.output_format[:400],
        boundary_conditions=boundaries,
        allows_negative_values=allows_negative,
        allows_duplicates=allows_duplicates,
        guaranteed_sorted=guaranteed_sorted,
        allows_empty_input=allows_empty,
        overflow_risk_from_constraints=overflow_risk,
        min_input_size=min_size,
        max_input_size=max_size,
        min_element_value=min_val,
        max_element_value=max_val,
        potential_complexity_requirement=complexity_req,
        common_failure_categories=list(dict.fromkeys(common_failures)),
        statement_schema_inconsistencies=inconsistencies,
        unknown_properties=unknowns,
    )
