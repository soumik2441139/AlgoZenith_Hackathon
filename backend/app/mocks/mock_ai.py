"""Contract-compliant Mock AI Intelligence Service (clearly labeled as simulated)."""

from __future__ import annotations

from backend.app.schemas.contracts import (
    AIAnalysis,
    Explanation,
    ProgressiveHint,
    SCHEMA_VERSION,
    SuspectedWeakness,
    TestStrategy,
    ValidationReport,
    VerificationStatus,
)
from database.models import Problem


class MockAIServiceAdapter:
    """Simulated AI service adapter conforming to shared CodeDNA v1.0.0 contracts."""

    async def health(self) -> dict:
        return {
            "status": "ok",
            "mode": "mock",
            "is_simulated": True,
            "provider": "mock-provider",
            "model": "codedna-simulated-v1",
        }

    async def analyze_submission(
        self,
        problem: Problem,
        source_code: str,
        mistake_history: list[dict],
        profile_id: str | None = None,
    ) -> AIAnalysis:
        weaknesses: list[SuspectedWeakness] = []
        strategies: list[TestStrategy] = []

        # Heuristic suspicion generation (explicitly marked as unverified AI hypotheses)
        code = source_code
        pid = problem.problem_id

        if pid == "max-element-negative" and ("mx = 0" in code or "mx=0" in code):
            weaknesses.append(
                SuspectedWeakness(
                    category="incorrect_initialization",
                    description="Suspected zero-sentinel initialization: if every array element is negative, output may stay at 0.",
                    suggested_strategy_id="all-negative-values",
                    verification_status=VerificationStatus.simulated_mock,
                )
            )
        elif pid == "array-sum-overflow" and "long long" not in code:
            weaknesses.append(
                SuspectedWeakness(
                    category="integer_overflow",
                    description="Suspected 32-bit signed integer accumulator: constraints allow sums exceeding 2^31 - 1.",
                    suggested_strategy_id="overflow-stress",
                    verification_status=VerificationStatus.simulated_mock,
                )
            )
        elif pid == "two-sum-unsorted" and "sort(" not in code and "unordered_set" not in code and "unordered_map" not in code:
            weaknesses.append(
                SuspectedWeakness(
                    category="invalid_sortedness_assumption",
                    description="Suspected two-pointer monotonicity assumption without sorting or hashing.",
                    suggested_strategy_id="unsorted-permutation",
                    verification_status=VerificationStatus.simulated_mock,
                )
            )
        elif pid == "binary-search-boundary" and "lower_bound" not in code:
            weaknesses.append(
                SuspectedWeakness(
                    category="binary_search_boundary_error",
                    description="Suspected early return on first equality match without continuing to narrow left boundary.",
                    suggested_strategy_id="duplicate-cluster",
                    verification_status=VerificationStatus.simulated_mock,
                )
            )
        elif pid == "subarray-duplicates" and "unordered_set" in code and "unordered_map" not in code:
            weaknesses.append(
                SuspectedWeakness(
                    category="duplicate_handling",
                    description="Suspected set-based prefix lookup that drops duplicate prefix-sum multiplicities.",
                    suggested_strategy_id="zero-duplicate-prefix",
                    verification_status=VerificationStatus.simulated_mock,
                )
            )
        else:
            weaknesses.append(
                SuspectedWeakness(
                    category=problem.category or "missing_edge_cases",
                    description="Hypothesis: test boundary constraints and adversarial edge cases against stated input specification.",
                    suggested_strategy_id=(
                        problem.default_strategies[0]["strategy_id"]
                        if problem.default_strategies
                        else "boundary-extrema"
                    ),
                    verification_status=VerificationStatus.simulated_mock,
                )
            )

        historical_categories = {m.get("category") for m in mistake_history}
        for idx, raw in enumerate(problem.default_strategies or []):
            prio = raw.get("priority", idx + 1)
            source = "ai"
            if raw.get("target_category") in historical_categories:
                prio = max(0, prio - 1)
                source = "mistake_memory"
            strategies.append(
                TestStrategy(
                    strategy_id=raw["strategy_id"],
                    name=raw["name"],
                    description=raw["description"],
                    priority=prio,
                    target_category=raw.get("target_category"),
                    source=source,
                )
            )

        strategies.sort(key=lambda s: s.priority)

        return AIAnalysis(
            schema_version=SCHEMA_VERSION,
            suspected_weaknesses=weaknesses,
            recommended_strategies=strategies,
            verification_status=VerificationStatus.simulated_mock,
            provider="mock-provider",
            model="codedna-simulated-v1",
            summary=(
                "Simulated AI analysis generated "
                f"{len(weaknesses)} unverified hypothesis(es) and prioritized {len(strategies)} test strategy(ies)."
            ),
            diagnostics="MOCK MODE: Hypotheses are simulated for local development and are not live LLM output.",
            data_source="mock",
            is_simulated=True,
        )

    async def explain_report(
        self,
        problem: Problem,
        source_code: str,
        report: ValidationReport,
    ) -> Explanation:
        failing = next((r for r in report.results if r.verdict.value in {"fail", "runtime_error", "time_limit_exceeded"}), None)
        raw_hints = problem.hints or [
            "Re-read the problem constraints and check extreme input values.",
            "Trace your algorithm on the failing counterexample line by line.",
            "Verify initialization, integer widths, and boundary conditions.",
        ]
        hints = [
            ProgressiveHint(level=1, title="Conceptual Check", content=raw_hints[0]),
            ProgressiveHint(
                level=2,
                title="Target Assumption",
                content=raw_hints[1] if len(raw_hints) > 1 else raw_hints[0],
            ),
            ProgressiveHint(
                level=3,
                title="Reasoning Guidance",
                content=raw_hints[2] if len(raw_hints) > 2 else raw_hints[-1],
            ),
        ]

        if failing:
            exposing = (
                failing.counterexample.reduced_input
                if failing.counterexample and failing.counterexample.reduction_succeeded
                else failing.input_data
            )
            return Explanation(
                schema_version=SCHEMA_VERSION,
                what_failed=f"Observed {failing.verdict.value} on strategy '{failing.strategy_id}'.",
                expected_behavior=f"Expected output: {failing.expected_output!r}",
                observed_behavior=f"Actual output: {failing.actual_output!r}",
                investigation_guidance=(
                    "Compare your assumption on the reduced counterexample against the problem constraints. "
                    "Note: this explanation is simulated from the mock AI adapter."
                ),
                progressive_hints=hints,
                exposing_input=exposing,
                inferred_assumption=f"Likely category: {problem.category.replace('_', ' ')}",
                suggested_category=problem.category,
                verification_status=VerificationStatus.simulated_mock,
                data_source="mock",
                is_simulated=True,
            )

        return Explanation(
            schema_version=SCHEMA_VERSION,
            what_failed="No failing test was discovered in the executed suite.",
            expected_behavior="All executed tests matched the reference output.",
            observed_behavior=f"{report.tests_passed}/{report.tests_executed} tests passed.",
            investigation_guidance=(
                "Passing a finite test suite does not prove mathematical correctness. "
                "Consider increasing test count or adding targeted edge-case strategies."
            ),
            progressive_hints=hints,
            suggested_category=None,
            verification_status=VerificationStatus.simulated_mock,
            data_source="mock",
            is_simulated=True,
        )
