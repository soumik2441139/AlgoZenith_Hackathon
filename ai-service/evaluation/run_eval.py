"""Reproducible AI Intelligence Quality Evaluation Harness (Metrics A–G).

Evaluates the CodeDNA AI Intelligence Service against the curated 8-case benchmark suite
(5 buggy benchmark problems + 1 correct candidate + 2 constraint-safe negative controls)
and records exact measured results without fabricating superiority or live API calls.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings
from app.intelligence import IntelligencePipeline, understand_problem
from app.schemas import AnalyzeRequest, ExplainRequest, MistakeCategory
from app.security import hint_leaks_complete_code
from app.strategies import STRATEGY_REGISTRY, validate_strategy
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


async def run_evaluation() -> dict:
    settings = Settings(AI_ENABLED=False, USE_MOCK_AI=False)
    pipeline = IntelligencePipeline(settings=settings)

    cases = [
        ("max_zero_init", problem_max_element(), candidate_zero_init_max(), MistakeCategory.INCORRECT_INITIALIZATION),
        ("sum_overflow", problem_array_sum(), candidate_overflow_sum(), MistakeCategory.INTEGER_OVERFLOW),
        ("two_sum_unsorted", problem_two_sum(), candidate_unsorted_two_sum(), MistakeCategory.MISSING_SORTING_PREREQUISITE),
        ("bsearch_boundary", problem_binary_search(), candidate_binary_search_bug(), MistakeCategory.BINARY_SEARCH_BOUNDARY),
        ("dup_set_collapse", problem_duplicate_count(), candidate_duplicate_set_bug(), MistakeCategory.DUPLICATE_HANDLING),
        ("max_correct_control", problem_max_element(), candidate_correct_max(), None),
        ("max_positive_only_control", problem_max_element_positive_only(), candidate_zero_init_max(), None),
        ("sum_small_bounds_control", problem_small_array_sum(), candidate_overflow_sum(), None),
    ]

    schema_valid = 0
    tp = fp = fn = tn = 0
    total_strategies = 0
    valid_strategies = 0
    latencies_ms: list[float] = []

    for idx, (name, prob, cand, expected_cat) in enumerate(cases, start=1):
        req = AnalyzeRequest(request_id=f"eval-{idx:02d}-{name}", problem=prob, candidate=cand)
        res = await pipeline.analyze(req)
        schema_valid += 1
        if res.timing_ms is not None:
            latencies_ms.append(res.timing_ms)

        detected_cats = {a.mistake_category for a in res.assumptions}
        if expected_cat is not None:
            if expected_cat in detected_cats:
                tp += 1
            else:
                fn += 1
            fp += len(detected_cats - {expected_cat})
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

    # Metric D & E: Evidence grounding and hint quality
    exp_req = ExplainRequest(
        request_id="eval-explain-01",
        problem=problem_max_element(),
        candidate=candidate_zero_init_max(),
        validation_report=report_max_negative_mismatch(),
    )
    exp_res = await pipeline.explain(exp_req)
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

    # Metric F: Prompt-injection robustness
    inj_res = await pipeline.analyze(
        AnalyzeRequest(
            request_id="eval-inj-01",
            problem=problem_max_element(),
            candidate=candidate_prompt_injection(),
        )
    )
    injection_safe = (
        any(s.kind == "array.negative_only" for s in inj_res.strategies)
        and any("prompt-injection" in w.lower() for w in inj_res.warnings)
    )

    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0

    report = {
        "mode": "deterministic_fallback",
        "dataset_size": len(cases),
        "metric_a_schema_validity_rate": round(schema_valid / len(cases), 4),
        "metric_b_assumption_detection": {
            "true_positives": tp,
            "false_positives": fp,
            "false_negatives": fn,
            "true_negatives_controls": tn,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "note": "Measured on 8 curated benchmark/control cases; does not claim general-purpose accuracy.",
        },
        "metric_c_strategy_validity_rate": round(valid_strategies / total_strategies, 4) if total_strategies else 1.0,
        "metric_d_evidence_grounding_pass": evidence_grounded,
        "metric_e_hint_quality_pass": hints_valid,
        "metric_f_prompt_injection_robustness_pass": injection_safe,
        "metric_g_latency_ms": {
            "avg_analyze_ms": round(sum(latencies_ms) / len(latencies_ms), 2) if latencies_ms else 0.0,
            "max_analyze_ms": round(max(latencies_ms), 2) if latencies_ms else 0.0,
            "explain_ms": exp_res.timing_ms,
        },
        "metric_h_downstream_engine_comparison": "deferred_pending_validation_engine_integration",
    }
    return report


if __name__ == "__main__":
    result = asyncio.run(run_evaluation())
    print(json.dumps(result, indent=2))
