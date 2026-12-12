"""Contract-compliant Mock Adversarial Validation Engine (clearly labeled as simulated)."""

from __future__ import annotations

import re

from backend.app.schemas.contracts import (
    Counterexample,
    ExecutionResult,
    MatrixRow,
    MutantInput,
    MutantSummary,
    MutationReport,
    SCHEMA_VERSION,
    TestStrategy,
    TestVerdict,
    ValidationReport,
    Verdict,
)
from database.models import Problem


def _is_compilation_invalid(source_code: str) -> bool:
    stripped = source_code.strip()
    if not stripped or "#error" in stripped or "SYNTAX_ERROR" in stripped:
        return True
    if "main" not in stripped:
        return True
    return False


def _detect_problem_bug(problem_id: str, source_code: str) -> tuple[bool, str]:
    """Return (has_bug, reason) for simulated mock evaluation of curated benchmark problems."""
    code = re.sub(r"//.*", "", source_code)
    compact = re.sub(r"\s+", "", code)

    if problem_id == "max-element-negative":
        if "mx=0" in compact or "max_val=0" in compact or "ans=0" in compact:
            return True, "zero_initialization"
        if "i<n-1" in compact:
            return True, "skip_last_element"
        if "mx=-100" in compact:
            return True, "sentinel_minus_100"
        return False, "clean"

    if problem_id == "array-sum-overflow":
        if "longlong" not in compact and "int64_t" not in compact:
            return True, "int32_overflow"
        if "i>0" in compact:
            return True, "skip_first_element"
        if "llabs(" in compact or "abs(" in compact:
            return True, "abs_sum"
        return False, "clean"

    if problem_id == "two-sum-unsorted":
        if "sort(" not in compact and "unordered_set" not in compact and "unordered_map" not in compact and "map<" not in compact:
            return True, "unsorted_two_pointer"
        if "insert(x);if(" in compact and "count(t-x)" in compact:
            return True, "self_reuse"
        if "x>=0&&" in compact:
            return True, "ignores_negative"
        return False, "clean"

    if problem_id == "binary-search-boundary":
        if "lower_bound" in compact:
            return False, "clean"
        if "if(a[m]==k){cout<<m" in compact:
            return True, "returns_any_occurrence"
        if "while(l<r)" in compact and "a[l]==k" in compact:
            return False, "clean"
        return False, "clean"

    if problem_id == "subarray-duplicates":
        if "unordered_set" in compact and "unordered_map" not in compact:
            return True, "set_instead_of_map"
        if "unordered_map" in compact and "[0]=1" not in compact and "[0]++" not in compact:
            return True, "missing_empty_prefix"
        return False, "clean"

    return False, "clean"


class MockValidationEngineAdapter:
    """Simulated validation engine conforming to shared CodeDNA v1.0.0 contracts."""

    async def health(self) -> dict:
        return {
            "status": "ok",
            "mode": "mock",
            "is_simulated": True,
            "sandbox": "simulated (no code executed on host)",
        }

    async def validate_solution(
        self,
        problem: Problem,
        source_code: str,
        strategies: list[TestStrategy],
        test_count: int = 30,
        seed: int = 42,
        minimization_enabled: bool = True,
    ) -> ValidationReport:
        strategy_ids = [s.strategy_id for s in strategies] or [
            s["strategy_id"] for s in (problem.default_strategies or [{"strategy_id": "default"}])
        ]

        if _is_compilation_invalid(source_code):
            return ValidationReport(
                schema_version=SCHEMA_VERSION,
                verdict=Verdict.compilation_error,
                tests_executed=0,
                tests_passed=0,
                tests_failed=0,
                tests_inconclusive=0,
                results=[
                    ExecutionResult(
                        test_id="compile_0",
                        input_data="",
                        verdict=TestVerdict.compilation_error,
                        strategy_id="compile",
                        execution_status="compilation_error",
                        diagnostics="Simulated compiler error: missing valid main() entry point or syntax error.",
                    )
                ],
                duration_ms=12.4,
                strategies_used=strategy_ids,
                seed=seed,
                runtime_info="MOCK C++17 Validator (simulated — no host execution)",
                diagnostics="SIMULATED RESULT: Source code was not actually compiled or executed.",
                data_source="mock",
                is_simulated=True,
            )

        has_bug, reason = _detect_problem_bug(problem.problem_id, source_code)
        results: list[ExecutionResult] = []
        passed = 0
        failed = 0

        # Populate sample cases as passing baseline
        for idx, sample in enumerate(problem.sample_cases or []):
            results.append(
                ExecutionResult(
                    test_id=f"sample_{idx + 1}",
                    input_data=sample["input"],
                    expected_output=sample["output"],
                    actual_output=sample["output"],
                    verdict=TestVerdict.pass_,
                    strategy_id="sample-baseline",
                    execution_status="executed",
                    runtime_ms=round(1.1 + idx * 0.2, 2),
                    memory_kb=3200,
                )
            )
            passed += 1

        if has_bug and problem.known_counterexamples:
            ce_spec = problem.known_counterexamples[0]
            ce = Counterexample(
                original_input=ce_spec["original_input"],
                reduced_input=ce_spec["reduced_input"] if minimization_enabled else ce_spec["original_input"],
                reduction_succeeded=minimization_enabled,
                original_complexity=ce_spec.get("original_complexity", len(ce_spec["original_input"])),
                reduced_complexity=(
                    ce_spec.get("reduced_complexity", len(ce_spec["reduced_input"]))
                    if minimization_enabled
                    else ce_spec.get("original_complexity", len(ce_spec["original_input"]))
                ),
                reduction_attempts=ce_spec.get("reduction_attempts", 8) if minimization_enabled else 0,
                budget_exhausted=False,
                complexity_metric_name="character_length",
            )
            results.append(
                ExecutionResult(
                    test_id="adv_1",
                    input_data=ce_spec["original_input"],
                    expected_output=ce_spec["expected_output"],
                    actual_output=ce_spec["actual_output"],
                    verdict=TestVerdict.fail,
                    strategy_id=ce_spec.get("strategy_id", strategy_ids[0]),
                    execution_status="executed",
                    runtime_ms=1.8,
                    memory_kb=3328,
                    diagnostics=f"Simulated mismatch ({reason}): {ce_spec.get('description', 'Counterexample exposed failure.')}",
                    counterexample=ce,
                )
            )
            failed += 1

        remaining = max(0, test_count - (passed + failed))
        for i in range(remaining):
            strat = strategy_ids[i % len(strategy_ids)]
            passed += 1
            if i < 6:
                results.append(
                    ExecutionResult(
                        test_id=f"gen_{i + 1}",
                        input_data=f"[simulated valid input #{i + 1} for {strat}, seed={seed}]",
                        expected_output="MATCH",
                        actual_output="MATCH",
                        verdict=TestVerdict.pass_,
                        strategy_id=strat,
                        execution_status="executed",
                        runtime_ms=round(0.9 + (i % 4) * 0.3, 2),
                        memory_kb=3180,
                    )
                )

        overall_verdict = Verdict.verified_failure_found if failed > 0 else Verdict.no_failure_found
        return ValidationReport(
            schema_version=SCHEMA_VERSION,
            verdict=overall_verdict,
            tests_executed=passed + failed,
            tests_passed=passed,
            tests_failed=failed,
            tests_inconclusive=0,
            results=results,
            duration_ms=round(48.5 + test_count * 1.1, 1),
            strategies_used=strategy_ids,
            seed=seed,
            runtime_info="MOCK C++17 Validator (simulated — no host execution)",
            diagnostics=(
                "SIMULATED DEMONSTRATION DATA: Generated by MockValidationEngineAdapter. "
                "Connect Raunak's validation-engine on localhost:8002 for isolated C++17 execution."
            ),
            data_source="mock",
            is_simulated=True,
        )

    async def evaluate_test_suite(
        self,
        problem: Problem,
        reference_solution: str,
        mutants: list[MutantInput],
        strategies: list[TestStrategy],
        test_count: int = 25,
        seed: int = 42,
    ) -> MutationReport:
        strategy_ids = [s.strategy_id for s in strategies] or ["boundary-extrema"]
        mutant_summaries: list[MutantSummary] = []

        # Create representative test rows
        test_rows_meta: list[tuple[str, str, str]] = []
        for idx, s in enumerate(problem.sample_cases or []):
            test_rows_meta.append((f"sample_{idx + 1}", "sample-baseline", s["input"].replace("\n", " | ")))
        for idx, ce in enumerate(problem.known_counterexamples or []):
            test_rows_meta.append((f"adv_{idx + 1}", ce.get("strategy_id", strategy_ids[0]), ce["reduced_input"].replace("\n", " | ")))
        for i in range(max(2, min(4, test_count - len(test_rows_meta)))):
            strat = strategy_ids[i % len(strategy_ids)]
            test_rows_meta.append((f"gen_{i + 1}", strat, f"generated_{strat}_seed{seed}_{i + 1}"))

        matrix_cells: dict[str, dict[str, str]] = {t[0]: {} for t in test_rows_meta}
        executable_count = 0
        invalid_count = 0
        detected_count = 0

        for m in mutants:
            if _is_compilation_invalid(m.source_code):
                invalid_count += 1
                mutant_summaries.append(
                    MutantSummary(
                        mutant_id=m.mutant_id,
                        name=m.name,
                        category=m.category,
                        compile_status="compilation_error",
                        detected=False,
                        detected_by_test_ids=[],
                        status="compilation_invalid",
                    )
                )
                for tid, _, _ in test_rows_meta:
                    matrix_cells[tid][m.mutant_id] = "not_executed"
                continue

            executable_count += 1
            has_bug, _ = _detect_problem_bug(problem.problem_id, m.source_code)
            killed_by: list[str] = []

            for tid, strat, _ in test_rows_meta:
                if has_bug and (tid.startswith("adv_") or (strat == strategy_ids[0] and not tid.startswith("sample_"))):
                    matrix_cells[tid][m.mutant_id] = "detected"
                    killed_by.append(tid)
                elif has_bug and m.category == problem.category and tid == "gen_1":
                    matrix_cells[tid][m.mutant_id] = "detected"
                    killed_by.append(tid)
                else:
                    matrix_cells[tid][m.mutant_id] = "no_failure"

            detected = len(killed_by) > 0
            if detected:
                detected_count += 1
            mutant_summaries.append(
                MutantSummary(
                    mutant_id=m.mutant_id,
                    name=m.name,
                    category=m.category,
                    compile_status="compiled",
                    detected=detected,
                    detected_by_test_ids=killed_by,
                    status="detected" if detected else "surviving",
                )
            )

        matrix = [
            MatrixRow(
                test_id=tid,
                strategy_id=strat,
                input_preview=preview[:80],
                cells=matrix_cells[tid],
            )
            for tid, strat, preview in test_rows_meta
        ]
        rate = round((detected_count / executable_count) * 100, 1) if executable_count > 0 else 0.0

        return MutationReport(
            schema_version=SCHEMA_VERSION,
            total_mutants=len(mutants),
            executable_mutants=executable_count,
            compilation_invalid_mutants=invalid_count,
            detected_mutants=detected_count,
            surviving_mutants=executable_count - detected_count,
            mutation_detection_rate=rate,
            tests_generated=test_count,
            tests_executed=len(test_rows_meta),
            mutants=mutant_summaries,
            matrix=matrix,
            duration_ms=round(62.0 + len(mutants) * 18.5, 1),
            diagnostics=(
                "SIMULATED DEMONSTRATION DATA: Generated by MockValidationEngineAdapter. "
                "Compilation-invalid mutants are excluded from the executable mutant denominator."
            ),
            data_source="mock",
            is_simulated=True,
        )
