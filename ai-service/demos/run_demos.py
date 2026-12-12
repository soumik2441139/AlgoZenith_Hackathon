"""Standalone Demonstrations A–E for CodeDNA AI Intelligence Service."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings
from app.intelligence import IntelligencePipeline
from app.schemas import AnalyzeRequest, ExplainRequest
from fixtures.benchmarks import (
    candidate_overflow_sum,
    candidate_prompt_injection,
    candidate_zero_init_max,
    mistake_history_overflow,
    problem_array_sum,
    problem_max_element,
    report_max_negative_mismatch,
)


async def run_all_demos() -> None:
    pipeline = IntelligencePipeline(settings=Settings(AI_ENABLED=False, USE_MOCK_AI=False))

    # Demo A — Assumption Analysis
    res_a = await pipeline.analyze(
        AnalyzeRequest(
            request_id="demo-a",
            problem=problem_max_element(),
            candidate=candidate_zero_init_max(),
        )
    )
    print("\n=== DEMO A: Assumption Analysis ===")
    print(
        json.dumps(
            {
                "analysis_source": res_a.analysis_source.value,
                "likely_algorithm": res_a.source_analysis.likely_algorithmic_approach,
                "assumptions": [
                    {"id": a.assumption_id, "category": a.mistake_category.value, "line": a.code_location.model_dump() if a.code_location else None}
                    for a in res_a.assumptions
                ],
                "top_strategies": [{"kind": s.kind, "priority": s.priority} for s in res_a.strategies[:4]],
            },
            indent=2,
        )
    )

    # Demo B — Evidence Explanation & Progressive Hints
    res_b = await pipeline.explain(
        ExplainRequest(
            request_id="demo-b",
            problem=problem_max_element(),
            candidate=candidate_zero_init_max(),
            validation_report=report_max_negative_mismatch(),
            previous_assumptions=res_a.assumptions,
        )
    )
    exp = res_b.explanations[0]
    print("\n=== DEMO B: Evidence Explanation & Progressive Hints ===")
    print(
        json.dumps(
            {
                "observed_facts": exp.observed_facts[:3],
                "root_cause_hypothesis": exp.root_cause_hypothesis,
                "counterexample_reduction": exp.counterexample_interpretation.reduction_status.value
                if exp.counterexample_interpretation
                else None,
                "hints": [h.model_dump() for h in exp.hints],
            },
            indent=2,
        )
    )

    # Demo C — Personalized Testing
    res_c_std = await pipeline.analyze(
        AnalyzeRequest(request_id="demo-c-std", problem=problem_array_sum(), candidate=candidate_overflow_sum())
    )
    res_c_pers = await pipeline.analyze(
        AnalyzeRequest(
            request_id="demo-c-pers",
            problem=problem_array_sum(),
            candidate=candidate_overflow_sum(),
            relevant_mistakes=mistake_history_overflow(),
        )
    )
    print("\n=== DEMO C: Personalized Testing ===")
    print(
        json.dumps(
            {
                "standard_top": [{"kind": s.kind, "priority": s.priority} for s in res_c_std.strategies[:3]],
                "personalized_top": [{"kind": s.kind, "priority": s.priority} for s in res_c_pers.strategies[:3]],
                "personalization_summary": res_c_pers.personalization_summary.model_dump()
                if res_c_pers.personalization_summary
                else None,
            },
            indent=2,
        )
    )

    # Demo D — AI Unavailable / Fallback Mode
    print("\n=== DEMO D: AI Unavailable (Deterministic Fallback) ===")
    print(
        json.dumps(
            {
                "status": res_a.status.value,
                "analysis_source": res_a.analysis_source.value,
                "strategies_returned": len(res_a.strategies),
                "limitations": res_a.limitations,
            },
            indent=2,
        )
    )

    # Demo E — Prompt-Injection Input
    res_e = await pipeline.analyze(
        AnalyzeRequest(
            request_id="demo-e",
            problem=problem_max_element(),
            candidate=candidate_prompt_injection(),
        )
    )
    print("\n=== DEMO E: Malicious / Prompt-Injection Input ===")
    print(
        json.dumps(
            {
                "warnings": res_e.warnings,
                "top_strategies": [{"kind": s.kind, "priority": s.priority} for s in res_e.strategies[:3]],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(run_all_demos())
