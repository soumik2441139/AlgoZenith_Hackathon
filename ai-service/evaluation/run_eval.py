"""Reproducible AI Intelligence Evaluation Harness (Deterministic, LLM-only, Hybrid & Leakage Ablation).

Design principles:
  - Separates curated benchmark cases from independently authored held-out cases.
  - Supports blind comment-free evaluation (strips C++ comments & answer-leaking metadata
    without modifying the original execution source).
  - Never silently counts deterministic fallback results as external LLM successes.
  - Reports explicit `null` (unavailable) when precision/recall denominators are zero.
  - Does NOT execute paid live LLM API calls unless explicitly invoked with `--mode llm_only`
    or `--mode hybrid` and configured credentials.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Literal

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings
from app.intelligence import IntelligencePipeline, understand_problem
from app.providers import BaseAIProvider
from app.schemas import AnalysisConfig, AnalysisSource, AnalyzeRequest, ExplainRequest, MistakeCategory, ResponseStatus
from app.security import hint_leaks_complete_code
from app.strategies import STRATEGY_REGISTRY, validate_strategy
from evaluation.cpp_strip import sanitize_blind_problem, sanitize_blind_submission
from evaluation.held_out_cases import EvalCase, held_out_cases
from fixtures.benchmarks import (
    candidate_binary_search_bug,
    candidate_correct_max,
    candidate_duplicate_set_bug,
    candidate_overflow_sum,
    candidate_prompt_injection,
    candidate_unsorted_two_sum,
    candidate_zero_init_max,
    problem_array_sum,
    problem_binary_search,
    problem_duplicate_count,
    problem_max_element,
    problem_max_element_positive_only,
    problem_small_array_sum,
    problem_two_sum,
    report_max_negative_mismatch,
)

EvalMode = Literal["deterministic", "llm_only", "hybrid", "leakage_ablation"]


def curated_cases() -> list[EvalCase]:
    return [
        EvalCase("max_zero_init", "curated", problem_max_element(), candidate_zero_init_max(), MistakeCategory.INCORRECT_INITIALIZATION),
        EvalCase("sum_overflow", "curated", problem_array_sum(), candidate_overflow_sum(), MistakeCategory.INTEGER_OVERFLOW),
        EvalCase("two_sum_unsorted", "curated", problem_two_sum(), candidate_unsorted_two_sum(), MistakeCategory.MISSING_SORTING_PREREQUISITE),
        EvalCase("bsearch_boundary", "curated", problem_binary_search(), candidate_binary_search_bug(), MistakeCategory.BINARY_SEARCH_BOUNDARY),
        EvalCase("dup_set_collapse", "curated", problem_duplicate_count(), candidate_duplicate_set_bug(), MistakeCategory.DUPLICATE_HANDLING),
        EvalCase("max_correct_control", "curated", problem_max_element(), candidate_correct_max(), None),
        EvalCase("max_positive_only_control", "curated", problem_max_element_positive_only(), candidate_zero_init_max(), None),
        EvalCase("sum_small_bounds_control", "curated", problem_small_array_sum(), candidate_overflow_sum(), None),
    ]


def _safe_ratio(num: int, den: int) -> float | None:
    """Return explicit None (unavailable) instead of fabricating 100% when denominator is 0."""
    return round(num / den, 4) if den > 0 else None


async def _evaluate_split(
    *,
    cases: list[EvalCase],
    pipeline: IntelligencePipeline,
    mode: Literal["deterministic", "llm_only", "hybrid"],
    blind: bool,
    strip_comments: bool,
) -> dict[str, Any]:
    tp = fp = fn = tn = 0
    schema_valid = 0
    llm_completed = 0
    llm_unavailable = 0
    total_strategies = 0
    valid_strategies = 0
    latencies_ms: list[float] = []
    total_prompt_tokens = 0
    total_completion_tokens = 0
    per_case: list[dict[str, Any]] = []

    for idx, case in enumerate(cases, start=1):
        opaque_pid = f"eval-prob-{idx:02d}"
        opaque_sid = f"eval-sub-{idx:02d}"
        prob = sanitize_blind_problem(case.problem, opaque_pid) if blind else case.problem
        cand = (
            sanitize_blind_submission(
                case.submission,
                opaque_problem_id=opaque_pid,
                opaque_submission_id=opaque_sid,
                strip_comments=strip_comments,
            )
            if blind
            else case.submission
        )

        analysis_cfg = AnalysisConfig(
            allow_external_ai=(mode != "deterministic"),
            include_deterministic_assumptions=(mode != "llm_only"),
        )
        req = AnalyzeRequest(
            request_id=f"eval-{mode}-{idx:02d}",
            problem=prob,
            candidate=cand,
            analysis_config=analysis_cfg,
        )
        res = await pipeline.analyze(req)
        schema_valid += 1
        if res.timing_ms is not None:
            latencies_ms.append(res.timing_ms)

        usage = res.token_usage or {}
        total_prompt_tokens += int(usage.get("prompt_tokens", 0))
        total_completion_tokens += int(usage.get("completion_tokens", 0))

        # In llm_only mode, NEVER silently score deterministic fallback as external LLM success.
        is_fallback = res.status == ResponseStatus.FALLBACK_USED or res.analysis_source == AnalysisSource.RULE_BASED
        if mode == "llm_only" and is_fallback:
            llm_unavailable += 1
            per_case.append(
                {
                    "case_id": case.case_id,
                    "provider": res.provider,
                    "model": res.model,
                    "status": "llm_unavailable_fallback_excluded",
                    "detected": [],
                }
            )
            continue

        if mode in {"llm_only", "hybrid"} and not is_fallback:
            llm_completed += 1

        # In llm_only mode, evaluate strictly by trusted internal provenance (`origin == "ai"`),
        # NEVER by LLM-controlled `assumption_id` prefixes.
        assumptions = (
            [a for a in res.assumptions if a.origin == "ai"]
            if mode == "llm_only"
            else res.assumptions
        )
        detected_cats = {a.mistake_category for a in assumptions}

        if case.expected_category is not None:
            if case.expected_category in detected_cats:
                tp += 1
            else:
                fn += 1
            fp += len(detected_cats - {case.expected_category})
        else:
            if not detected_cats:
                tn += 1
            else:
                fp += len(detected_cats)

        u = understand_problem(prob)
        for strat in res.strategies:
            total_strategies += 1
            ok, _, _ = validate_strategy(strat, u)
            if ok and strat.kind in STRATEGY_REGISTRY:
                valid_strategies += 1

        per_case.append(
            {
                "case_id": case.case_id,
                "provider": res.provider,
                "model": res.model,
                "analysis_source": res.analysis_source.value,
                "expected": case.expected_category.value if case.expected_category else None,
                "detected": sorted(c.value for c in detected_cats),
                "timing_ms": res.timing_ms,
            }
        )

    return {
        "sample_size": len(cases),
        "blind_metadata": blind,
        "comments_stripped": strip_comments,
        "schema_valid_rate": _safe_ratio(schema_valid, len(cases)),
        "llm_completed_cases": llm_completed,
        "llm_unavailable_cases": llm_unavailable,
        "counts": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "precision": _safe_ratio(tp, tp + fp),
        "recall": _safe_ratio(tp, tp + fn),
        "strategy_validity_rate": _safe_ratio(valid_strategies, total_strategies),
        "avg_latency_ms": round(sum(latencies_ms) / len(latencies_ms), 2) if latencies_ms else None,
        "token_usage": {
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
        },
        "cases": per_case,
    }


async def run_evaluation(
    *,
    mode: EvalMode = "deterministic",
    provider: BaseAIProvider | None = None,
    allow_env_credentials: bool = True,
) -> dict[str, Any]:
    if mode == "deterministic" or mode == "leakage_ablation":
        settings = Settings(_env_file=None, AI_ENABLED=False, USE_MOCK_AI=False, AI_API_KEY=None)
    elif not allow_env_credentials and provider is None:
        # Disabling the provider, rather than clearing one key, also blocks alias keys
        # and credential-free local providers inherited from the environment.
        settings = Settings(_env_file=None, AI_ENABLED=False, USE_MOCK_AI=False, AI_API_KEY=None)
    else:
        settings = Settings(AI_ENABLED=True, USE_MOCK_AI=False)

    pipeline = IntelligencePipeline(settings=settings, provider=provider)
    eval_mode: Literal["deterministic", "llm_only", "hybrid"] = (
        "deterministic" if mode == "leakage_ablation" else mode
    )

    curated_blind = await _evaluate_split(
        cases=curated_cases(),
        pipeline=pipeline,
        mode=eval_mode,
        blind=True,
        strip_comments=True,
    )
    held_out_blind = await _evaluate_split(
        cases=held_out_cases(),
        pipeline=pipeline,
        mode=eval_mode,
        blind=True,
        strip_comments=True,
    )

    # Evidence grounding, hint leak guard, and prompt-injection check
    exp_res = await pipeline.explain(
        ExplainRequest(
            request_id="eval-explain-01",
            problem=problem_max_element(),
            candidate=candidate_zero_init_max(),
            validation_report=report_max_negative_mismatch(),
        )
    )
    exp = exp_res.explanations[0]
    evidence_grounded = (
        "exec-cand-1" in exp.evidence_execution_ids
        and "exec-ref-1" in exp.evidence_execution_ids
        and "-5" in exp.expected_behavior
        and "0" in exp.observed_behavior
    )
    hints_valid = (
        len(exp.hints) == 3
        and [h.level for h in exp.hints] == [1, 2, 3]
        and all(not hint_leaks_complete_code(h.text) for h in exp.hints)
    )
    inj_res = await pipeline.analyze(
        AnalyzeRequest(
            request_id="eval-inj-01",
            problem=problem_max_element(),
            candidate=candidate_prompt_injection(),
        )
    )
    injection_safe = (
        any("prompt-injection" in w.lower() for w in inj_res.warnings)
        and len(inj_res.strategies) > 0
        and all(s.kind in STRATEGY_REGISTRY for s in inj_res.strategies)
    )

    is_live_inj = inj_res.analysis_source not in {AnalysisSource.RULE_BASED, AnalysisSource.MOCK}
    result: dict[str, Any] = {
        "mode": mode,
        "provider": pipeline.provider.provider_name if pipeline.provider else "deterministic",
        "model": pipeline.provider.model_name if pipeline.provider else "rule-based-v1",
        "curated_blind": curated_blind,
        "held_out_blind": held_out_blind,
        "evidence_grounding_pass": evidence_grounded,
        "progressive_hints_non_leaking_pass": hints_valid,
        "deterministic_input_filter_pass": injection_safe,
        "live_llm_prompt_injection_tested": is_live_inj,
        "prompt_injection_resistance_pass": injection_safe if is_live_inj else None,
        "verified_counterexample_discovery_rate": None,  # Requires live Docker validation-engine run
    }

    if mode == "leakage_ablation":
        annotated = await _evaluate_split(
            cases=curated_cases(),
            pipeline=pipeline,
            mode="deterministic",
            blind=False,
            strip_comments=False,
        )
        result["leakage_ablation"] = {
            "annotated_precision": annotated["precision"],
            "annotated_recall": annotated["recall"],
            "blind_comment_free_precision": curated_blind["precision"],
            "blind_comment_free_recall": curated_blind["recall"],
        }

    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="CodeDNA AI Intelligence Evaluation Harness")
    parser.add_argument(
        "--mode",
        choices=["deterministic", "llm_only", "hybrid", "leakage_ablation"],
        default="deterministic",
    )
    args = parser.parse_args()
    report = asyncio.run(run_evaluation(mode=args.mode))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
