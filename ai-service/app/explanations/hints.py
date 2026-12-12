"""Module I — Progressive Reasoning Hint Engine.

Generates a 3-level sequence of hints (conceptual question -> evidence connection ->
directional guidance) without disclosing complete corrected source code.
"""

from __future__ import annotations

from app.schemas import FailureKind, LearningHint, MistakeCategory
from app.security import hint_leaks_complete_code


def _sanitize_hint_text(text: str, fallback: str) -> str:
    """Guarantee a hint never leaks complete corrected C++ code."""
    cleaned = text.strip()
    if not cleaned or hint_leaks_complete_code(cleaned):
        return fallback
    return cleaned[:780]


def generate_deterministic_hints(
    category: MistakeCategory,
    failure_kind: FailureKind,
    reduced_stdin: str,
    expected_stdout: str,
    actual_stdout: str,
) -> list[LearningHint]:
    """Produce 3 progressive, evidence-connected reasoning hints without revealing full code."""
    input_preview = reduced_stdin.strip().replace("\n", " | ")[:120]
    exp_preview = expected_stdout.strip()[:80]
    act_preview = actual_stdout.strip()[:80]

    if failure_kind == FailureKind.TIME_LIMIT:
        return [
            LearningHint(
                level=1,
                stage="conceptual_question",
                text="How does your algorithm's operation count grow as the input size approaches the maximum formal constraint?",
            ),
            LearningHint(
                level=2,
                stage="evidence_connection",
                text=f"On the failing input (`{input_preview}`), the candidate exceeded the configured time limit while the reference completed.",
            ),
            LearningHint(
                level=3,
                stage="directional_guidance",
                text="Look for nested loops or repeated linear scans that can be replaced with a hash lookup, sorting, or prefix/two-pointer invariant.",
            ),
        ]

    if failure_kind == FailureKind.RUNTIME_ERROR:
        return [
            LearningHint(
                level=1,
                stage="conceptual_question",
                text="Are every array index, pointer dereference, and divisor guaranteed to stay valid for minimum-size or boundary inputs?",
            ),
            LearningHint(
                level=2,
                stage="evidence_connection",
                text=f"The candidate terminated with a runtime error on `{input_preview}` where the reference produced `{exp_preview}`.",
            ),
            LearningHint(
                level=3,
                stage="directional_guidance",
                text="Check loop termination bounds, base cases for small n, and any division/modulo by zero on this reduced input.",
            ),
        ]

    templates: dict[MistakeCategory, tuple[str, str, str]] = {
        MistakeCategory.INCORRECT_INITIALIZATION: (
            "Is the answer guaranteed to be non-negative under the problem's formal constraints?",
            f"On the reduced input `{input_preview}`, the reference returned `{exp_preview}` while your solution returned `{act_preview}`. What value did your accumulator start at?",
            "Consider initializing your tracked answer from an actual input element (or the numeric minimum for the value type) rather than a fixed literal like 0.",
        ),
        MistakeCategory.INTEGER_OVERFLOW: (
            "Can the cumulative sum or intermediate arithmetic result exceed the 32-bit signed integer limit under the formal constraints?",
            f"On `{input_preview}`, the reference produced `{exp_preview}` whereas your candidate produced `{act_preview}`, which is consistent with integer wrap-around.",
            "Check the bit width of every accumulator and intermediate expression (including literals or multiplication operands) and use a 64-bit integer type where needed.",
        ),
        MistakeCategory.MISSING_SORTING_PREREQUISITE: (
            "Does your pointer-movement rule rely on the input elements being ordered?",
            f"Trace your pointer updates on `{input_preview}`: the reference found `{exp_preview}`, while your candidate produced `{act_preview}`.",
            "Consider whether the problem guarantees sorted input; if not, either sort with index tracking or use an order-independent lookup structure.",
        ),
        MistakeCategory.BINARY_SEARCH_BOUNDARY: (
            "When your search interval shrinks to a single element (or the target sits at index 0 or n - 1), does your loop inspect that element?",
            f"On `{input_preview}`, the reference returned `{exp_preview}` while your candidate returned `{act_preview}`.",
            "Double-check whether your interval is closed [l, r] or half-open [l, r), and ensure the loop condition and bound updates match that convention consistently.",
        ),
        MistakeCategory.DUPLICATE_HANDLING: (
            "Does your data structure or comparison preserve repeated occurrences of the same value?",
            f"On `{input_preview}`, the reference returned `{exp_preview}` while your candidate returned `{act_preview}`.",
            "Check whether a set or strict inequality is collapsing duplicate values; consider tracking element frequencies or adjusting boundary comparisons.",
        ),
    }

    default_tuple = (
        "Which input property or boundary condition in the formal specification might your solution be assuming without verifying?",
        f"On the reduced input `{input_preview}`, the reference output `{exp_preview}` differs from your candidate output `{act_preview}`.",
        "Walk through your candidate's state transitions step by step on this reduced input to pinpoint the exact line where state diverges from the specification.",
    )

    h1, h2, h3 = templates.get(category, default_tuple)
    return [
        LearningHint(level=1, stage="conceptual_question", text=h1),
        LearningHint(level=2, stage="evidence_connection", text=h2),
        LearningHint(level=3, stage="directional_guidance", text=h3),
    ]


def validate_or_fallback_hints(
    ai_hints: object,
    deterministic_hints: list[LearningHint],
) -> tuple[list[LearningHint], list[str]]:
    """Validate AI-proposed hints for progression and non-disclosure; fall back per level if unsafe."""
    warnings: list[str] = []
    if not isinstance(ai_hints, list) or not ai_hints:
        if ai_hints is not None and not isinstance(ai_hints, list):
            warnings.append("AI provider returned non-list hints field; used deterministic hints.")
        return deterministic_hints, warnings

    by_level: dict[int, LearningHint] = {}
    stage_by_level = {
        1: "conceptual_question",
        2: "evidence_connection",
        3: "directional_guidance",
    }

    for item in ai_hints:
        if not isinstance(item, dict):
            continue
        lvl = item.get("level")
        txt = item.get("text")
        if lvl not in {1, 2, 3} or not isinstance(txt, str):
            continue
        det_fallback = deterministic_hints[lvl - 1].text
        if hint_leaks_complete_code(txt):
            warnings.append(f"AI hint level {lvl} disclosed code and was replaced with a safe reasoning hint.")
            safe_text = det_fallback
        else:
            safe_text = _sanitize_hint_text(txt, det_fallback)
        by_level[lvl] = LearningHint(
            level=lvl,
            stage=stage_by_level[lvl],  # type: ignore[arg-type]
            text=safe_text,
        )

    final_hints = [by_level.get(lvl, deterministic_hints[lvl - 1]) for lvl in (1, 2, 3)]
    return final_hints, warnings
