from concurrent.futures import ThreadPoolExecutor
import hashlib
import re
from time import monotonic
from typing import Protocol

from .inputs import TestCase, complexity, generate_tests, make_case, parse_input, reductions
from .models import (
    CaseEvidence, Counterexample, ExecutionResult, GeneratedTests, GenerateRequest, Limits,
    MutantResult, MutationReport, MutationRequest, Replay, StructuredError, Submission,
    ValidationReport, ValidationRequest, WorkRequest,
)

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

    def supports_batch(self) -> bool:
        return callable(getattr(self.runner, "run_batch", None))

    def supports_parallel_remote(self) -> bool:
        return getattr(self.runner, "startup_timeout_seconds", 0) > 0

    def run(self, artifact: bytes, case: TestCase, deadline: float | None = None) -> ExecutionResult | None:
        stop = self.deadline if deadline is None else min(self.deadline, deadline)
        if stop - monotonic() < self.limits.run_seconds:
            return None
        if getattr(self.runner, "startup_timeout_seconds", 0) > 0:
            return self.runner.run(artifact, case.stdin, self.limits.run_seconds,
                                   workflow_deadline=stop)
        return self.runner.run(artifact, case.stdin, self.limits.run_seconds)

    def run_batch(
        self,
        artifact: bytes,
        cases: list[TestCase],
        deadline: float | None = None,
    ) -> list[ExecutionResult] | None:
        stop = self.deadline if deadline is None else min(self.deadline, deadline)
        if stop - monotonic() < self.limits.run_seconds:
            return None
        return self.runner.run_batch(
            artifact,
            [case.stdin for case in cases],
            self.limits.run_seconds,
            workflow_deadline=stop,
        )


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
        suite = generate(request) if stdin is None else GeneratedTests(
            seed=request.seed, warnings=[],
            cases=[make_case(request.problem, parse_input(request.problem, stdin), "provided")],
        )
        report = ValidationReport(
            problem=request.problem, candidate_id=request.candidate.id, verdict="inconclusive",
            planned_cases=len(suite.cases), complete=False, warnings=suite.warnings,
            replay=self._replay(request, [request.candidate], suite.cases),
        )
        if not suite.cases:
            report.error = StructuredError(code="no_valid_tests", message="No valid inputs were generated.")
            return report

        if work.supports_parallel_remote():
            with ThreadPoolExecutor(max_workers=2) as pool:
                ref_fut = pool.submit(work.compile, request.reference)
                cand_fut = pool.submit(work.compile, request.candidate)
                reference, report.reference_compile = ref_fut.result()
                candidate, report.candidate_compile = cand_fut.result()
        else:
            reference, report.reference_compile = work.compile(request.reference)
            candidate = None

        if reference is None:
            report.error = self._compile_error(report.reference_compile, reference=True)
            return report
        if not work.supports_parallel_remote():
            candidate, report.candidate_compile = work.compile(request.candidate)
        if candidate is None:
            report.error = self._compile_error(report.candidate_compile)
            return report

        comparator = COMPARATORS[request.problem.comparator]
        if work.supports_batch() and len(suite.cases) > 1:
            with ThreadPoolExecutor(max_workers=2) as pool:
                ref_batch_fut = pool.submit(work.run_batch, reference, suite.cases)
                cand_batch_fut = pool.submit(work.run_batch, candidate, suite.cases)
                ref_results = ref_batch_fut.result()
                cand_results = cand_batch_fut.result()
            if ref_results is None or cand_results is None:
                report.error = _budget_error()
            else:
                for case, expected, observed in zip(suite.cases, ref_results, cand_results):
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
        else:
            for case in suite.cases:
                evidence = self._compare(work, case, reference, candidate, comparator)
                if evidence is None:
                    report.error = _budget_error()
                    break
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
            if report.error is None or report.error.code == "reference_failure":
                report.counterexample = self._reduce(work, request.problem, failed, reference, candidate, comparator)
        elif report.complete:
            report.verdict = "no_failure_found"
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
        suite = generate(request)
        replay = self._replay(request, request.mutants, suite.cases)
        reference, result = work.compile(request.reference)
        reference_cases, error = self._reference_cases(work, reference, result, suite.cases)
        comparator = COMPARATORS[request.problem.comparator]
        if len(reference_cases) == len(suite.cases) and suite.cases and (
            error is None or error.code == "reference_failure"
        ):
            mutants = [
                self._mutant(work, mutant, suite.cases, reference_cases, comparator)
                for mutant in request.mutants
            ]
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
        return MutationReport(
            problem=request.problem, reference_compile=result, cases=suite.cases,
            reference_cases=reference_cases, replay=replay,
            duration_ms=work.elapsed_ms(),
            complete=error is None and inconclusive == 0, mutants=mutants,
            supplied=len(mutants), executable=executable, detected=detected, surviving=surviving,
            compile_invalid=invalid, inconclusive=inconclusive,
            detection_rate=detected / (detected + surviving) if detected + surviving else None,
            test_effectiveness=len(hits) / len(suite.cases) if executable and suite.cases else None,
            warnings=suite.warnings, error=error,
        )

    def _reference_cases(self, work, artifact, result, cases):
        if artifact is None:
            return {}, self._compile_error(result, reference=True)
        if not cases:
            return {}, StructuredError(code="no_valid_tests", message="No valid inputs were generated.")
        results = {}
        error = None
        if work.supports_batch() and len(cases) > 1:
            batch = work.run_batch(artifact, cases)
            if batch is None:
                return results, _budget_error()
            for case, res in zip(cases, batch):
                results[case.id] = res
                if res.status == "infrastructure_error":
                    return results, _sandbox_error()
                if res.status != "ok":
                    error = _reference_error()
            return results, error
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
        if work.supports_batch() and len(cases) > 1:
            ok_cases = [case for case in cases if expected[case.id].status == "ok"]
            batch = work.run_batch(artifact, ok_cases) if ok_cases else []
            if batch is not None:
                cand_by_id = {case.id: res for case, res in zip(ok_cases, batch)}
                for case in cases:
                    reference = expected[case.id]
                    candidate = cand_by_id.get(case.id) if reference.status == "ok" else None
                    evidence = _evidence(case, reference, candidate, comparator)
                    comparisons.append(evidence)
                    if evidence.outcome == "infrastructure_error":
                        break
                    if evidence.outcome in VERIFIED:
                        hits.append(case.id)
        else:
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
