"""Phase 5 — Evidence-Driven AI Diagnosis & Verdict-Immutability Guard.

Produces structured, strictly evidence-grounded diagnoses from verified execution
outputs while clearly separating:
  - Confirmed execution evidence (from the isolated validation engine)
  - Inferred root-cause hypotheses
  - Suggested corrections
  - Unverified hypotheses

AI is NEVER permitted to invent compiler/runtime output or override the validation
engine's authoritative verdict.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from app.schemas import (
    Assumption,
    ExecutionResult,
    FailureKind,
    ProblemSpec,
    Submission,
    ValidationReport,
    Verdict,
)

MAX_PROMPT_SOURCE_CHARS = 4000
MAX_PROMPT_STDIN_CHARS = 512
MAX_PROMPT_OUTPUT_CHARS = 256


def _estimate_complexity(source: str) -> tuple[str, str]:
    """Conservatively estimate time and space complexity from candidate C++ structure."""
    loop_depth = 0
    max_depth = 0
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("//"):
            continue
        if re.search(r"\b(for|while)\s*\(", stripped):
            loop_depth += 1
            max_depth = max(max_depth, loop_depth)
        if "}" in stripped and loop_depth > 0:
            loop_depth = max(0, loop_depth - stripped.count("}"))

    has_sort = bool(re.search(r"\bstd::sort\b|\bsort\s*\(", source))
    has_container = bool(re.search(r"\b(vector|unordered_map|map|set|unordered_set|deque|queue|stack)\b", source))

    if max_depth >= 3:
        time_c = "O(N^3) (estimated from nested loops)"
    elif max_depth == 2:
        time_c = "O(N^2) (estimated from nested loops)"
    elif has_sort:
        time_c = "O(N log N) (estimated from sorting)"
    elif max_depth == 1:
        time_c = "O(N) (estimated from single-level loop)"
    else:
        time_c = "O(1) (estimated; no loops detected)"

    space_c = "O(N) (estimated from dynamic container allocation)" if has_container else "O(1) auxiliary (estimated)"
    return time_c, space_c


def _locate_suspicious_line(source: str, category: str) -> str:
    """Identify the most relevant candidate source line without fabricating line numbers."""
    lines = source.splitlines()
    patterns: dict[str, str] = {
        "incorrect_initialization": r"\b(ans|res|max_val|best|mx|result)\s*=\s*0\b",
        "integer_overflow": r"\bint\s+.*(sum|total|ans|res|acc)\b",
        "boundary_error": r"\b(<=|>=|<|>)\s*(n|size|high|right|r)\b",
        "duplicate_handling": r"\b(mid|m)\b.*==|\breturn\s+(mid|m)\b",
        "time_complexity": r"\b(for|while)\s*\(",
    }
    pat = patterns.get(category.lower())
    if pat:
        for idx, line in enumerate(lines, start=1):
            if re.search(pat, line):
                return f"Line {idx}: `{line.strip()[:100]}`"
    return "No single suspicious line isolated; inspect core loop and boundary conditions."


def build_bounded_evidence_prompt(
    *,
    problem: ProblemSpec,
    candidate: Submission,
    report: ValidationReport,
    historical_mistakes: list[str] | None = None,
    ai_mode: Literal["fast", "deep"] = "fast",
) -> dict[str, Any]:
    """Construct a bounded, structured evidence payload for Fast or Deep AI analysis."""
    ce = report.counterexamples[0] if report.counterexamples else None
    exec_by_id: dict[str, ExecutionResult] = {e.execution_id: e for e in report.executions}
    cand_exec = exec_by_id.get(ce.candidate_execution_id) if ce else None
    ref_exec = exec_by_id.get(ce.reference_execution_id) if ce else None

    src = getattr(candidate, "source", "") or getattr(candidate, "source_code", "")
    return {
        "ai_mode": ai_mode,
        "problem_id": problem.problem_id,
        "problem_title": problem.title,
        "input_schema": dict(getattr(problem, "input_schema", {}) or {}),
        "authoritative_verdict": report.verdict.value,
        "candidate_source_excerpt": src[:MAX_PROMPT_SOURCE_CHARS],
        "failed_testcase": (ce.reduced_test.stdin[:MAX_PROMPT_STDIN_CHARS] if ce else None),
        "original_testcase": (
            (getattr(ce, "original_test", None) or ce.reduced_test).stdin[:MAX_PROMPT_STDIN_CHARS] if ce else None
        ),
        "expected_output": (ref_exec.stdout[:MAX_PROMPT_OUTPUT_CHARS] if ref_exec else None),
        "actual_output": (cand_exec.stdout[:MAX_PROMPT_OUTPUT_CHARS] if cand_exec else None),
        "compiler_or_runtime_diagnostics": (
            (cand_exec.stderr or "")[:MAX_PROMPT_OUTPUT_CHARS] if cand_exec else None
        ),
        "historical_mistakes": list((historical_mistakes or [])[:8]),
        "instruction": (
            "Analyze ONLY the confirmed execution evidence. Never invent compiler output or "
            "override the authoritative_verdict. Label hypotheses as inferred."
        ),
    }


def build_evidence_diagnosis(
    *,
    problem: ProblemSpec,
    candidate: Submission,
    report: ValidationReport,
    previous_assumptions: list[Assumption] | None = None,
    ai_mode: Literal["fast", "deep"] = "fast",
) -> dict[str, Any]:
    """Generate a structured, evidence-grounded diagnosis separating facts from hypotheses."""
    ce = report.counterexamples[0] if report.counterexamples else None
    exec_by_id: dict[str, ExecutionResult] = {e.execution_id: e for e in report.executions}
    cand_exec = exec_by_id.get(ce.candidate_execution_id) if ce else None
    ref_exec = exec_by_id.get(ce.reference_execution_id) if ce else None
    src = getattr(candidate, "source", "") or getattr(candidate, "source_code", "")
    time_c, space_c = _estimate_complexity(src)

    evidence_refs: list[str] = [f"verdict:{report.verdict.value}"]
    confirmed_facts: list[str] = [f"Validation engine authoritative verdict: {report.verdict.value}."]
    if ce is not None:
        evidence_refs.append(f"counterexample:{ce.counterexample_id}")
        evidence_refs.append(f"candidate_exec:{ce.candidate_execution_id}")
        evidence_refs.append(f"reference_exec:{ce.reference_execution_id}")
        confirmed_facts.append(
            f"Confirmed failing input ({ce.failure_kind.value}): {ce.reduced_test.stdin.strip()[:120]!r}."
        )
        if ref_exec is not None and cand_exec is not None:
            confirmed_facts.append(
                f"Reference printed {ref_exec.stdout.strip()[:80]!r}; "
                f"candidate printed {cand_exec.stdout.strip()[:80]!r} (exit={cand_exec.exit_code})."
            )

    matched_asm = previous_assumptions[0] if previous_assumptions else None
    category = matched_asm.mistake_category.value if matched_asm else "unclassified_failure"
    if ce is not None and ce.failure_kind == FailureKind.TIME_LIMIT:
        category = "time_complexity"
    elif cand_exec is not None and ref_exec is not None:
        if cand_exec.stdout.strip() == "0" and ref_exec.stdout.strip().startswith("-"):
            category = "incorrect_initialization"
        elif "-" in cand_exec.stdout.strip() and not ref_exec.stdout.strip().startswith("-"):
            category = "integer_overflow"

    suspicious_location = _locate_suspicious_line(src, category)

    if report.verdict == Verdict.NO_FAILURE_OBSERVED or ce is None:
        return {
            "ai_mode": ai_mode,
            "authoritative_verdict": report.verdict.value,
            "root_cause_hypothesis": "No failing execution evidence was observed within the executed test budget.",
            "suspicious_location": "None identified from executed cases.",
            "faulty_assumption": "None confirmed (non-exhaustive validation).",
            "observed_failure_explanation": "All executed cases matched the reference implementation; this is not a mathematical proof of correctness.",
            "suggested_correction": "No change required based on current evidence; consider running THOROUGH profile for broader coverage.",
            "time_complexity": time_c,
            "space_complexity": space_c,
            "confidence": 0.45,
            "evidence_refs": evidence_refs,
            "verification_status": "unverified_hypothesis",
            "claim_boundaries": {
                "confirmed_execution_evidence": confirmed_facts,
                "inferred_root_cause": [],
                "suggested_correction": [],
                "unverified_hypotheses": ["Passing tested inputs does not prove absence of bugs on untested inputs."],
            },
        }

    suggestions: dict[str, tuple[str, str, str]] = {
        "incorrect_initialization": (
            "Candidate likely initializes an accumulator/maximum to 0 instead of the first array element.",
            "Assumes input contains at least one non-negative value.",
            "Initialize the running maximum with A[0] (or std::numeric_limits<long long>::min()) before iterating.",
        ),
        "integer_overflow": (
            "Candidate likely accumulates large integer sums in a 32-bit signed `int`, causing wraparound.",
            "Assumes intermediate and final sums fit within 32-bit signed integer bounds.",
            "Use 64-bit `long long` for the accumulator and intermediate arithmetic.",
        ),
        "time_complexity": (
            "Candidate exceeded the execution time limit on a valid input within problem constraints.",
            "Assumes worst-case input size is small enough for current loop nesting.",
            "Reduce asymptotic complexity (e.g., use hash map, two pointers, or binary search).",
        ),
    }
    hyp, faulty, fix = suggestions.get(
        category,
        (
            f"Candidate diverged from the trusted reference on a verified input ({ce.failure_kind.value}).",
            matched_asm.summary if matched_asm else "Implicit edge-case or boundary assumption violated by the counterexample.",
            "Trace the candidate step-by-step on the minimized counterexample and guard the failing branch/boundary.",
        ),
    )

    return {
        "ai_mode": ai_mode,
        "authoritative_verdict": report.verdict.value,
        "root_cause_hypothesis": hyp,
        "suspicious_location": suspicious_location,
        "faulty_assumption": faulty,
        "observed_failure_explanation": " ".join(confirmed_facts),
        "suggested_correction": fix,
        "time_complexity": time_c,
        "space_complexity": space_c,
        "confidence": 0.82 if category in suggestions else 0.62,
        "evidence_refs": evidence_refs,
        "verification_status": "inferred_from_verified_evidence",
        "claim_boundaries": {
            "confirmed_execution_evidence": confirmed_facts,
            "inferred_root_cause": [hyp, faulty],
            "suggested_correction": [fix],
            "unverified_hypotheses": [
                "Complexity estimates and suggested fixes are inferred and must be re-verified by the execution engine."
            ],
        },
    }


def enforce_verdict_immutability(engine_verdict: str, diagnosis: dict[str, Any]) -> dict[str, Any]:
    """Guarantee that AI diagnosis output can never override the validation engine's verdict."""
    safe = dict(diagnosis)
    safe["authoritative_verdict"] = str(engine_verdict)
    return safe
