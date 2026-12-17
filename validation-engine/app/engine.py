from concurrent.futures import ThreadPoolExecutor
import hashlib
import re
from time import monotonic
from typing import Protocol

from .batch_protocol import BatchCaseInput, BatchExecutionOutcome
from .inputs import TestCase, complexity, generate_tests, make_case, parse_input, reductions
from .models import (
    CaseEvidence, Counterexample, ExecutionResult, GeneratedTests, GenerateRequest, Limits,
    MutantResult, MutationReport, MutationRequest, Replay, StructuredError, Submission,
    ValidationReport, ValidationRequest, WorkRequest,
)
from .telemetry import WorkflowTelemetry
from .test_generation import generate_v2

OUTPUT_WHITESPACE = re.compile(r"[^ \t\n\r\v\f]+", re.ASCII)
VERIFIED = {"wrong_answer", "runtime_error", "timeout", "memory_limit", "output_limit"}


def compare_tokens(expected: str, actual: str) -> bool:
    return OUTPUT_WHITESPACE.findall(expected) == OUTPUT_WHITESPACE.findall(actual)


COMPARATORS = {"tokens": compare_tokens}


class Runner(Protocol):
    def available(self) -> bool: ...
    def identity(self) -> str: ...
    def compile(self, source: str, timeout: float) -> tuple[bytes | None, ExecutionResult]: ...
    def run(self, artifact: bytes, stdin: str, timeout: float) -> ExecutionResult: ...


def _budget_error() -> StructuredError:
    return StructuredError(code="budget_exhausted", message="The workflow wall-time budget ended.")


def _sandbox_error() -> StructuredError:
    return StructuredError(
        code="sandbox_failure", message="The isolated execution environment was unavailable or failed.",
        retryable=True,
    )


def _reference_error() -> StructuredError:
    return StructuredError(code="reference_failure", message="The trusted reference did not complete successfully.")


def generate(request: GenerateRequest) -> GeneratedTests:
    cases, notes = generate_tests(request.problem, request.strategies, request.seed, request.count)
    warnings = [
        StructuredError(
            code="unsupported_strategy" if note.startswith("Unsupported strategy:") else "generation_limited",
            message=note,
        )
        for note in notes
    ]
    return GeneratedTests(seed=request.seed, cases=cases, warnings=warnings)


def _digest(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _evidence(case, reference, candidate, comparator) -> CaseEvidence:
    if reference.status == "infrastructure_error" or (
        candidate is not None and candidate.status == "infrastructure_error"
    ):
        outcome = "infrastructure_error"
        description = "The isolated runner failed to complete this comparison."
    elif reference.status != "ok":
        outcome = "reference_failure"
        description = f"The reference returned {reference.status}. This case is inconclusive."
    elif candidate.status != "ok":
        outcome = candidate.status
        description = f"The candidate returned {outcome} on a valid input the reference completed."
    elif not comparator(reference.stdout, candidate.stdout):
        outcome = "wrong_answer"
        description = (
            f"Expected {reference.stdout[:120]!r} from the reference. "
            f"The candidate printed {candidate.stdout[:120]!r}."
        )
    else:
        outcome = "match"
        description = "The candidate and reference produced the same output tokens."
    return CaseEvidence(case=case, outcome=outcome, reference=reference, candidate=candidate,
                        description=description)


class _Work:
    def __init__(self, runner: Runner, limits: Limits):
        self.runner = runner
        self.limits = limits
        self.started = monotonic()
        self.deadline = self.started + limits.wall_seconds

    def elapsed_ms(self) -> int:
        return round((monotonic() - self.started) * 1000)

    def compile(self, submission: Submission) -> tuple[bytes | None, ExecutionResult | None]:
        if self.deadline - monotonic() < self.limits.compile_seconds:
            return None, None
        if getattr(self.runner, "startup_timeout_seconds", 0) > 0:
            return self.runner.compile(submission.source, self.limits.compile_seconds,
                                       workflow_deadline=self.deadline)
        return self.runner.compile(submission.source, self.limits.compile_seconds)

    def supports_compile_and_run_batch(self) -> bool:
        return callable(getattr(self.runner, "compile_and_run_batch", None))

    def compile_and_run_batch(
        self,
        submission: Submission,
        cases: list[TestCase],
    ) -> BatchExecutionOutcome | None:
        if self.deadline - monotonic() < self.limits.run_seconds:
            return None
        batch_inputs = [
            BatchCaseInput(case_id=c.id, stdin=c.stdin, timeout_seconds=float(self.limits.run_seconds))
            for c in cases
        ]
        return self.runner.compile_and_run_batch(
            submission.source,
            batch_inputs,
            self.limits.compile_seconds,
            self.limits.run_seconds,
            workflow_deadline=self.deadline,
        )

    def run(self, artifact: bytes, case: TestCase, deadline: float | None = None) -> ExecutionResult | None:
        stop = self.deadline if deadline is None else min(self.deadline, deadline)
        if stop - monotonic() < self.limits.run_seconds:
            return None
        if getattr(self.runner, "startup_timeout_seconds", 0) > 0:
            return self.runner.run(artifact, case.stdin, self.limits.run_seconds,
                                   workflow_deadline=stop)
        return self.runner.run(artifact, case.stdin, self.limits.run_seconds)


class Engine:
    def __init__(self, runner: Runner):
        self.runner = runner

    def _replay(self, request: WorkRequest, submissions, cases: list[TestCase]) -> Replay:
        return Replay(
            problem_id=request.problem.id, problem_version=request.problem.version,
            reference_id=request.reference.id, reference_source_sha256=_digest(request.reference.source),
            submission_source_sha256={submission.id: _digest(submission.source) for submission in submissions},
            seed=request.seed, requested_strategies=request.strategies, requested_count=request.count,
            runner=self.runner.identity(), case_order=[case.id for case in cases],
            limits=request.limits,
        )

    def validate(self, request: ValidationRequest, stdin: str | None = None) -> ValidationReport:
        work = _Work(self.runner, request.limits)
        report = self._validate(work, request, stdin)
        report.duration_ms = work.elapsed_ms()
        return report

    def _validate(self, work: _Work, request: ValidationRequest, stdin: str | None) -> ValidationReport:
        t_gen = monotonic()
        if stdin is None:
            suite, gen_meta = generate_v2(
                request,
                profile=request.validation_profile,
                historical_mistake_categories=request.historical_mistake_categories,
            )
        else:
            suite = GeneratedTests(
                seed=request.seed, warnings=[],
                cases=[make_case(request.problem, parse_input(request.problem, stdin), "provided")],
            )
            gen_meta = {
                "profile": request.validation_profile,
                "seed": int(request.seed),
                "requested_count": 1,
                "effective_count": 1,
                "generated_count": 1,
                "unique_count": 1,
                "deduplicated_count": 0,
                "category_coverage": {"provided": 1},
                "strategies_used": ["provided"],
                "exhaustive": False,
            }
        gen_s = monotonic() - t_gen

        telemetry = WorkflowTelemetry(
            mode="programmer",
            provider=getattr(self.runner, "provider_name", self.runner.identity()),
            protocol_version="2.0" if work.supports_compile_and_run_batch() else "1.0",
            validation_profile=request.validation_profile,
            test_generation_s=gen_s,
            tests_generated=int(gen_meta.get("generated_count", len(suite.cases))),
            tests_unique=int(gen_meta.get("unique_count", len(suite.cases))),
            tests_deduplicated=int(gen_meta.get("deduplicated_count", 0)),
        )

        report = ValidationReport(
            problem=request.problem, candidate_id=request.candidate.id, verdict="inconclusive",
            planned_cases=len(suite.cases), complete=False, warnings=suite.warnings,
            validation_profile=request.validation_profile,
            generation_metadata=gen_meta,
            replay=self._replay(request, [request.candidate], suite.cases),
        )
        if not suite.cases:
            report.error = StructuredError(code="no_valid_tests", message="No valid inputs were generated.")
            telemetry.total_s = round(monotonic() - work.started, 4)
            report.metrics = telemetry.to_dict()
            return report

        comparator = COMPARATORS[request.problem.comparator]
        reference: bytes | None = None
        candidate: bytes | None = None

        if work.supports_compile_and_run_batch():
            # Performance V2: Exactly TWO isolated sandboxes (Sandbox A = Reference, Sandbox B = Candidate)
            # executing concurrently; each compiles ONCE and runs every testcase in a fresh child process.
            with ThreadPoolExecutor(max_workers=2) as pool:
                ref_fut = pool.submit(work.compile_and_run_batch, request.reference, suite.cases)
                cand_fut = pool.submit(work.compile_and_run_batch, request.candidate, suite.cases)
                ref_batch = ref_fut.result()
                cand_batch = cand_fut.result()

            telemetry.sandbox_invocations += 2
            telemetry.compilation_count += 2
            if ref_batch is not None:
                telemetry.add_sandbox_timings(ref_batch.timings)
            if cand_batch is not None:
                telemetry.add_sandbox_timings(cand_batch.timings)

            report.reference_compile = ref_batch.compile_result if ref_batch is not None else None
            report.candidate_compile = cand_batch.compile_result if cand_batch is not None else None

            if report.reference_compile is None or report.reference_compile.status != "ok":
                report.candidate_compile = None
                report.error = self._compile_error(report.reference_compile, reference=True)
                telemetry.total_s = round(monotonic() - work.started, 4)
                telemetry.cleanup_failures = int(getattr(self.runner, "cleanup_failures", 0))
                report.metrics = telemetry.to_dict()
                return report
            if report.candidate_compile is None or report.candidate_compile.status != "ok":
                report.error = self._compile_error(report.candidate_compile)
                telemetry.total_s = round(monotonic() - work.started, 4)
                telemetry.cleanup_failures = int(getattr(self.runner, "cleanup_failures", 0))
                report.metrics = telemetry.to_dict()
                return report

            t_cmp = monotonic()
            for case, expected, observed in zip(suite.cases, ref_batch.case_results, cand_batch.case_results):
                evidence = _evidence(
                    case,
                    expected,
                    observed if expected.status == "ok" else None,
                    comparator,
                )
                report.cases.append(evidence)
                if report.first_failure_ms is None and evidence.outcome in VERIFIED:
                    report.first_failure_ms = work.elapsed_ms()
                if evidence.outcome == "infrastructure_error":
                    report.error = _sandbox_error()
                    break
            telemetry.comparison_s = round(monotonic() - t_cmp, 4)
        else:
            reference, report.reference_compile = work.compile(request.reference)
            telemetry.sandbox_invocations += 1
            telemetry.compilation_count += 1
            if reference is None:
                report.error = self._compile_error(report.reference_compile, reference=True)
                telemetry.total_s = round(monotonic() - work.started, 4)
                report.metrics = telemetry.to_dict()
                return report
            candidate, report.candidate_compile = work.compile(request.candidate)
            telemetry.sandbox_invocations += 1
            telemetry.compilation_count += 1
            if candidate is None:
                report.error = self._compile_error(report.candidate_compile)
                telemetry.total_s = round(monotonic() - work.started, 4)
                report.metrics = telemetry.to_dict()
                return report

            for case in suite.cases:
                evidence = self._compare(work, case, reference, candidate, comparator)
                if evidence is None:
                    report.error = _budget_error()
                    break
                telemetry.sandbox_invocations += 1 + (1 if evidence.candidate is not None else 0)
                report.cases.append(evidence)
                if report.first_failure_ms is None and evidence.outcome in VERIFIED:
                    report.first_failure_ms = work.elapsed_ms()
                if evidence.outcome == "infrastructure_error":
                    report.error = _sandbox_error()
                    break

        failed = next((case for case in report.cases if case.outcome in VERIFIED), None)
        if any(case.outcome == "reference_failure" for case in report.cases) and report.error is None:
            report.error = _reference_error()
        report.complete = len(report.cases) == report.planned_cases and report.error is None
        if failed:
            report.verdict = "verified_failure"
            if request.async_minimization:
                # Phase 4: Return verified failure immediately with durable original counterexample;
                # background worker handles minimization asynchronously without blocking initial verdict.
                rows = parse_input(request.problem, failed.case.stdin)
                initial = list(complexity(rows))
                report.counterexample = Counterexample(
                    original=failed,
                    reduced=failed,
                    original_complexity=initial,
                    reduced_complexity=initial,
                    attempts=0,
                    duration_ms=0,
                    completed=False,
                    stop_reason="time_limit",
                )
                report.minimization_status = "pending"
            elif report.error is None or report.error.code == "reference_failure":
                if work.limits.reduction_attempts <= 0:
                    rows = parse_input(request.problem, failed.case.stdin)
                    initial = list(complexity(rows))
                    report.counterexample = Counterexample(
                        original=failed,
                        reduced=failed,
                        original_complexity=initial,
                        reduced_complexity=initial,
                        attempts=0,
                        duration_ms=0,
                        completed=False,
                        stop_reason="attempt_limit",
                    )
                    report.minimization_status = "skipped"
                else:
                    t_min = monotonic()
                    if reference is None or candidate is None:
                        reference, _ = work.compile(request.reference)
                        candidate, _ = work.compile(request.candidate)
                        telemetry.sandbox_invocations += 2
                        telemetry.compilation_count += 2
                    if reference is not None and candidate is not None:
                        report.counterexample = self._reduce(work, request.problem, failed, reference, candidate, comparator)
                        report.minimization_status = (
                            "completed"
                            if report.counterexample.stop_reason in ("search_exhausted", "attempt_limit")
                            else ("timed_out" if report.counterexample.stop_reason == "time_limit" else "failed")
                        )
                    else:
                        rows = parse_input(request.problem, failed.case.stdin)
                        initial = list(complexity(rows))
                        report.counterexample = Counterexample(
                            original=failed,
                            reduced=failed,
                            original_complexity=initial,
                            reduced_complexity=initial,
                            attempts=0,
                            duration_ms=0,
                            completed=False,
                            stop_reason="time_limit",
                        )
                        report.minimization_status = "timed_out"
                    telemetry.minimization_s = round(monotonic() - t_min, 4)
        elif report.complete:
            report.verdict = "no_failure_found"
            report.minimization_status = "skipped"

        telemetry.tests_executed = len(report.cases)
        telemetry.inconclusive_count = sum(
            1 for c in report.cases if c.outcome in ("reference_failure", "infrastructure_error")
        )
        telemetry.cleanup_failures = int(getattr(self.runner, "cleanup_failures", 0))
        telemetry.total_s = round(monotonic() - work.started, 4)
        telemetry.log_summary()
        report.metrics = telemetry.to_dict()
        return report

    @staticmethod
    def _compile_error(result: ExecutionResult | None, reference: bool = False) -> StructuredError:
        if result is None:
            return _budget_error()
        if result.status == "infrastructure_error":
            return _sandbox_error()
        if reference:
            return _reference_error()
        return StructuredError(
            code="candidate_compilation_failed",
            message=f"Candidate compilation did not produce an executable ({result.status}).",
        )

    @staticmethod
    def _compare(work, case, reference, candidate, comparator, deadline=None):
        expected = work.run(reference, case, deadline)
        if expected is None:
            return None
        observed = None
        if expected.status == "ok":
            observed = work.run(candidate, case, deadline)
            if observed is None:
                return None
        return _evidence(case, expected, observed, comparator)

    def _reduce(self, work, problem, original, reference, candidate, comparator) -> Counterexample:
        start = monotonic()
        deadline = min(work.deadline, start + work.limits.reduction_seconds)
        best = original
        rows = parse_input(problem, best.case.stdin)
        initial = complexity(rows)
        score = initial
        attempts = 0
        reason = "search_exhausted"
        seen = {original.case.id}
        while True:
            accepted = False
            for proposal in reductions(problem, rows, stop=lambda: monotonic() >= deadline):
                proposal_score = complexity(proposal)
                if proposal_score >= score:
                    continue
                try:
                    case = make_case(problem, proposal, "reduction")
                except ValueError:
                    continue
                if case.id in seen:
                    continue
                if attempts >= work.limits.reduction_attempts:
                    reason = "attempt_limit"
                    break
                if monotonic() + 2 * work.limits.run_seconds > deadline:
                    reason = "time_limit"
                    break
                seen.add(case.id)
                attempts += 1
                result = self._compare(work, case, reference, candidate, comparator, deadline)
                if result is None:
                    reason = "time_limit"
                    break
                if result.outcome == "infrastructure_error":
                    reason = "infrastructure_error"
                    break
                if result.outcome == original.outcome:
                    best, rows, score = result, proposal, proposal_score
                    accepted = True
                    break
            if not accepted:
                if reason == "search_exhausted" and monotonic() >= deadline:
                    reason = "time_limit"
                break
        return Counterexample(
            original=original, reduced=best, original_complexity=list(initial), reduced_complexity=list(score),
            attempts=attempts, duration_ms=int((monotonic() - start) * 1000),
            completed=reason == "search_exhausted", stop_reason=reason,
        )

    def mutation(self, request: MutationRequest) -> MutationReport:
        work = _Work(self.runner, request.limits)
        t_gen = monotonic()
        suite, gen_meta = generate_v2(
            request,
            profile=request.validation_profile,
            historical_mistake_categories=request.historical_mistake_categories,
        )
        gen_s = monotonic() - t_gen
        replay = self._replay(request, request.mutants, suite.cases)
        comparator = COMPARATORS[request.problem.comparator]
        telemetry = WorkflowTelemetry(
            mode="problem_setter",
            provider=getattr(self.runner, "provider_name", self.runner.identity()),
            protocol_version="2.0" if work.supports_compile_and_run_batch() else "1.0",
            validation_profile=request.validation_profile,
            test_generation_s=gen_s,
            tests_generated=int(gen_meta.get("generated_count", len(suite.cases))),
            tests_unique=int(gen_meta.get("unique_count", len(suite.cases))),
            tests_deduplicated=int(gen_meta.get("deduplicated_count", 0)),
        )

        if work.supports_compile_and_run_batch() and suite.cases:
            ref_batch = work.compile_and_run_batch(request.reference, suite.cases)
            telemetry.sandbox_invocations += 1
            telemetry.compilation_count += 1
            if ref_batch is not None:
                telemetry.add_sandbox_timings(ref_batch.timings)
            result = ref_batch.compile_result if ref_batch is not None else None
            reference_cases: dict[str, ExecutionResult] = {}
            error = None
            if result is None or result.status != "ok":
                error = self._compile_error(result, reference=True)
            else:
                for case, res in zip(suite.cases, ref_batch.case_results):
                    reference_cases[case.id] = res
                    if res.status == "infrastructure_error":
                        error = _sandbox_error()
                        break
                    if res.status != "ok":
                        error = _reference_error()

            if len(reference_cases) == len(suite.cases) and suite.cases and (
                error is None or error.code == "reference_failure"
            ):
                def _eval_mutant_batch(mutant: Submission) -> MutantResult:
                    mb = work.compile_and_run_batch(mutant, suite.cases)
                    if mb is None:
                        return MutantResult(id=mutant.id, status="inconclusive", compile=None)
                    telemetry.add_sandbox_timings(mb.timings)
                    c_res = mb.compile_result
                    if c_res.status != "ok":
                        st = "compile_invalid" if c_res.status == "compile_error" else "inconclusive"
                        return MutantResult(id=mutant.id, status=st, compile=c_res)
                    comparisons = []
                    hits = []
                    for case, cand_res in zip(suite.cases, mb.case_results):
                        ref_res = reference_cases[case.id]
                        ev = _evidence(case, ref_res, cand_res if ref_res.status == "ok" else None, comparator)
                        comparisons.append(ev)
                        if ev.outcome == "infrastructure_error":
                            break
                        if ev.outcome in VERIFIED:
                            hits.append(case.id)
                    st = "inconclusive"
                    if hits:
                        st = "detected"
                    elif len(comparisons) == len(suite.cases) and all(c.outcome == "match" for c in comparisons):
                        st = "survived"
                    return MutantResult(id=mutant.id, status=st, compile=c_res, cases=comparisons, detected_by=hits)

                with ThreadPoolExecutor(max_workers=min(2, len(request.mutants))) as pool:
                    mutants = list(pool.map(_eval_mutant_batch, request.mutants))
                telemetry.sandbox_invocations += len(request.mutants)
                telemetry.compilation_count += len(request.mutants)
            else:
                mutants = [MutantResult(id=mutant.id, status="inconclusive") for mutant in request.mutants]
        else:
            reference, result = work.compile(request.reference)
            telemetry.sandbox_invocations += 1
            telemetry.compilation_count += 1
            reference_cases, error = self._reference_cases(work, reference, result, suite.cases)
            telemetry.sandbox_invocations += len(reference_cases)
            if len(reference_cases) == len(suite.cases) and suite.cases and (
                error is None or error.code == "reference_failure"
            ):
                mutants = [
                    self._mutant(work, mutant, suite.cases, reference_cases, comparator)
                    for mutant in request.mutants
                ]
                telemetry.compilation_count += len(mutants)
                telemetry.sandbox_invocations += len(mutants) + sum(len(m.cases) for m in mutants)
            else:
                mutants = [MutantResult(id=mutant.id, status="inconclusive") for mutant in request.mutants]

        detected = sum(mutant.status == "detected" for mutant in mutants)
        surviving = sum(mutant.status == "survived" for mutant in mutants)
        invalid = sum(mutant.status == "compile_invalid" for mutant in mutants)
        inconclusive = sum(mutant.status == "inconclusive" for mutant in mutants)
        hits = {case for mutant in mutants for case in mutant.detected_by}
        executable = sum(mutant.compile is not None and mutant.compile.status == "ok" for mutant in mutants)
        if error is None and any(e.outcome == "infrastructure_error" for m in mutants for e in m.cases):
            error = _sandbox_error()
        if error is None and inconclusive:
            if any(m.compile and m.compile.status == "infrastructure_error" for m in mutants):
                error = _sandbox_error()
            else:
                error = StructuredError(code="mutation_incomplete", message="Some mutants could not be fully evaluated.")
        if error is None and any(
            mutant.compile and mutant.compile.status == "ok" and len(mutant.cases) < len(suite.cases)
            for mutant in mutants
        ):
            error = _budget_error()

        telemetry.tests_executed = len(reference_cases)
        telemetry.inconclusive_count = inconclusive
        telemetry.cleanup_failures = int(getattr(self.runner, "cleanup_failures", 0))
        telemetry.total_s = round(monotonic() - work.started, 4)
        telemetry.log_summary()
        return MutationReport(
            problem=request.problem, reference_compile=result, cases=suite.cases,
            reference_cases=reference_cases, replay=replay,
            duration_ms=work.elapsed_ms(),
            complete=error is None and inconclusive == 0, mutants=mutants,
            supplied=len(mutants), executable=executable, detected=detected, surviving=surviving,
            compile_invalid=invalid, inconclusive=inconclusive,
            detection_rate=detected / (detected + surviving) if detected + surviving else None,
            test_effectiveness=len(hits) / len(suite.cases) if executable and suite.cases else None,
            validation_profile=request.validation_profile,
            generation_metadata=gen_meta,
            metrics=telemetry.to_dict(),
            warnings=suite.warnings, error=error,
        )

    def _reference_cases(self, work, artifact, result, cases):
        if artifact is None:
            return {}, self._compile_error(result, reference=True)
        if not cases:
            return {}, StructuredError(code="no_valid_tests", message="No valid inputs were generated.")
        results = {}
        error = None
        for case in cases:
            result = work.run(artifact, case)
            if result is None:
                return results, _budget_error()
            results[case.id] = result
            if result.status == "infrastructure_error":
                return results, _sandbox_error()
            if result.status != "ok":
                error = _reference_error()
        return results, error

    @staticmethod
    def _mutant(work, mutant, cases, expected, comparator) -> MutantResult:
        artifact, result = work.compile(mutant)
        if artifact is None:
            status = "compile_invalid" if result and result.status == "compile_error" else "inconclusive"
            return MutantResult(id=mutant.id, status=status, compile=result)
        comparisons = []
        hits = []
        for case in cases:
            reference = expected[case.id]
            candidate = None
            if reference.status == "ok":
                candidate = work.run(artifact, case)
                if candidate is None:
                    break
            evidence = _evidence(case, reference, candidate, comparator)
            comparisons.append(evidence)
            if evidence.outcome == "infrastructure_error":
                break
            if evidence.outcome in VERIFIED:
                hits.append(case.id)
        status = "inconclusive"
        if hits:
            status = "detected"
        elif len(comparisons) == len(cases) and all(case.outcome == "match" for case in comparisons):
            status = "survived"
        return MutantResult(id=mutant.id, status=status, compile=result, cases=comparisons, detected_by=hits)
