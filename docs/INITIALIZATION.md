# CodeDNA initialization — 2026-12-12

Status: repository discovery complete. All API, schema, fixture, stack, port, and environment details below are proposals for team review, not approved or implemented contracts. No subsystem implementation has started.

## Repository and role

- Current branch: `soumik`; assigned teammate: Soumik, AI Intelligence and Architecture; owned implementation directory: `ai-service/`.
- Working tree was clean before initialization. `git fetch origin` succeeded after sandbox approval. Local `main` and `soumik`, and remote `main`, `soumik`, `raunak`, and `sagnik` all resolve to `4f4ab30`. Ahead/behind counts for `HEAD...origin/soumik` and `HEAD...origin/main` are both `0/0`. No merge is needed. Only `main` and `soumik` currently exist as local branches.
- Existing root contents: `.git/`, `.agents/`, `.gitignore`, `AGENTS.md`, `PROJECT_TRACKER.md`, and `README.md`. Before this initialization there were no service directories, contracts, fixtures, tests, dependency manifests, lockfiles, Docker configurations, or environment examples.
- README and tracker contained generic hackathon placeholders. The tracker now records the supplied project identity and discovery status. README is unchanged.
- Read: root `AGENTS.md`, tracker, README, ignore rules, `.agents/agents/architect.md`, and `.agents/agents/planner.md`. Delegated contract/planning analysis to an architecture/planning subagent. Inventoried all eight agent definitions and six skill directories. Implementation, UI, testing, security, and database resources were not applied because this task implements no services or UI.
- Branch instruction conflict: root AGENTS suggests `feat/*` branches; the specific initialization directive requires existing teammate branches. Follow `soumik` for this task. No branches were created or switched, and no commit, push, or merge was performed.

## Boundaries and dependencies

| Owner | Proposed directories | Responsibility | Dependencies |
| --- | --- | --- | --- |
| Soumik | `ai-service/` | Structured hypotheses, test recommendations, evidence-grounded explanations, progressive hints | Shared contracts and curated fixtures; replaceable LLM adapter; no engine imports |
| Raunak | `validation-engine/` | Input validity, generation, isolated execution, comparison, shrinking, mutation evaluation | Shared contracts, trusted references, secure execution runtime; no AI or database dependency |
| Sagnik | `frontend/`, `backend/`, `database/` | UI, orchestration, service adapters, persistence, mistake memory | Versioned service contracts; clearly labeled mock adapters for independent development |
| Team | `contracts/`, `fixtures/`, `integration-tests/`, `docs/` | Reviewed interfaces, benchmark library, integration checks, coordination | Coordinated changes across owners |

Data flow: frontend → application backend → AI service and validation engine independently. Only the engine establishes execution verdicts. The backend joins evidence and optional AI analysis, then persists results. AI is optional; deterministic validation must remain available without it.

Proposed technologies follow the directive: React, TypeScript, Vite, Tailwind; Python, FastAPI, Pydantic; SQLite; C++17 in a restricted execution environment; REST/JSON; Pytest, Vitest, Playwright. None is currently configured or verified. Docker availability and isolation behavior have not been tested.

Proposed configurable loopback defaults: frontend `5173`, application backend `8000`, AI `8001`, engine `8002`. Proposed environment names: `VITE_API_BASE_URL`, `AI_SERVICE_URL`, `VALIDATION_ENGINE_URL`, `DATABASE_URL`, `AI_PROVIDER`, `AI_MODEL`, and server-only `AI_API_KEY`; service bind host/port and resource limits must also be configurable. These names remain subject to team agreement. Never put secrets in `VITE_*` variables.

## Proposed v1 contracts

Proposed canonical source: `contracts/v1/` JSON Schema definitions and request/response examples, validated against Python and TypeScript representations. This directory has not been created. Every top-level payload has required `schema_version: "1.0"` and `request_id: string`; nested models inherit the enclosing version. Reject unsupported major versions. Fields below are required unless marked `?` (may be omitted, not implicitly nullable). IDs are opaque strings; timestamps are UTC RFC 3339. Bound all arrays, source, input, and output strings server-side.

| Model | Proposed fields and types |
| --- | --- |
| ProblemSpec | `problem_id`, `revision`, `title`, `statement`, `input_format`, `output_format`, `parser_id`, `validator_id`: strings; `input_schema`: JSON Schema; `comparator`: `tokens/exact`; `limits`: positive integer `time_ms`, `memory_mb`, `output_bytes`; `samples`: array of string `stdin`, `stdout` pairs; `reference_id?`: string |
| Submission | `submission_id`, `problem_id`, `problem_revision`, `source`: strings; `language`: `cpp17`; `role`: `candidate/reference/mutant`; `parent_submission_id?`: string |
| TestStrategy | `strategy_id`, `rationale`: strings; `kind`: engine registry string; `parameters`: object validated for that kind; `priority`: integer 0–100; `origin`: `predefined/ai/user`; `suspected_approach?`: string |
| TestCase | `test_id`, `problem_id`, `problem_revision`, `stdin`: strings; `strategy_ids`: string array; `generation`: object with `kind` = `curated/deterministic/randomized/reduced`, `seed?` integer; `input_validity`: `valid/invalid/unchecked`; `validation_errors?`: string array |
| ExecutionResult | `execution_id`, `submission_id`, `test_id`, `stdout`, `stderr`, `runner_version`, `environment_digest`: strings; `status`: `completed/compile_error/runtime_error/time_limit/memory_limit/output_limit/sandbox_error`; `stdout_truncated`, `stderr_truncated`: booleans; `exit_code?`: integer; `duration_ms?`: nonnegative number; `peak_memory_kb?`: nonnegative integer; `diagnostics?`: string |
| ValidationReport | `report_id`, `problem_id`, `problem_revision`, `candidate_id`, `reference_id`: strings; `verdict`: `counterexample_found/no_failure_observed/inconclusive`; `provenance`: `deterministic/simulated`; `seed`: integer; `tests`: TestCase array; `executions`: ExecutionResult array; `comparisons`: objects containing string `test_id`, `candidate_execution_id`, `reference_execution_id`, and `outcome` = `match/mismatch/candidate_failure/inconclusive`; `counterexamples`: Counterexample array; `errors`: StructuredError array; `created_at`: timestamp |
| Counterexample | `counterexample_id`, `original_test_id`, `candidate_execution_id`, `reference_execution_id`: strings; `reduced_test`: TestCase; `failure_kind`: `output_mismatch/runtime_error/time_limit/memory_limit/output_limit`; `reduction`: object with `status` = `reduced/unchanged/budget_exhausted/not_attempted`, nonnegative integer `attempts`, `minimality` = `not_proven` |
| MutationReport | `mutation_report_id`, `problem_id`, `problem_revision`, `reference_id`: strings; `mutant_ids`, `test_ids`: string arrays; `results`: objects with string `mutant_id`, `test_id`, optional string `report_id`, and `outcome` = `detected/survived/inconclusive/invalid_mutant`; `eligible_mutants`, `detected_mutants`: nonnegative integers; `detection_rate?`: number 0–1; `provenance`: `deterministic/simulated` |
| AIAnalysis | `analysis_id`, `submission_id`, `provider`, `model`: strings; `hypotheses`: objects with string `hypothesis_id`, `description`, `suspected_approach`, optional number `confidence` 0–1; `strategies`: TestStrategy array; `warnings`: string array; `created_at`: timestamp |
| Explanation | `explanation_id`, `report_id`, `counterexample_id`, `observed_behavior`: strings; `evidence_execution_ids`: string array; `root_cause_hypothesis?`: string; `hints`: objects with positive integer `level`, string `text`; `origin`: `ai/deterministic` |
| MistakeRecord | `mistake_id`, `programmer_id`, `problem_id`, `problem_revision`, `submission_id`, `report_id`: strings; `counterexample_ids`: string array; `observed_failure_kind`: Counterexample failure-kind enum; `status`: `open/resolved`; `created_at`: timestamp; `suspected_pattern?`, `resolved_by_submission_id?`: strings; `resolved_at?`: timestamp |
| StructuredError | `code`: agreed registry string; `message`, `request_id`: strings; `component`: `backend/ai/engine/database`; `retryable`: boolean; `field_errors?`: objects with string `path`, `message`; `diagnostic_id?`: string |
| WorkflowStatus | `workflow_id`: string; `mode`: `programmer/problem_setter`; `status`: `queued/running/completed/failed/cancelled`; `stage`: `accepted/analysis/generation/execution/reduction/explanation/persistence/finished`; `components`: object with `ai`, `engine`, `database`, each `available/unavailable/not_requested`; `warnings`: StructuredError array; `created_at`, `updated_at`: timestamps; `report_id?`, `mutation_report_id?`: strings; `error?`: StructuredError |

Proposed invariants:

- Parser, validator, and strategy identifiers select installed versioned implementations; requests cannot provide executable validator/generator code. Strategy parameters are checked by the engine, including those suggested by AI.
- Only valid inputs with successful reference execution can establish candidate counterexamples. Compilation errors are submission diagnostics. Reference failures and sandbox failures are inconclusive.
- Counterexample execution IDs refer to executions of the reduced input. Reduction preserves validity and the recorded failure predicate, without a global minimality claim. Randomized generation requires a seed; replay also needs source, fixture, strategy, and runtime versions.
- Simulated reports cannot create verified mistake records or real mutation scores. AI explanations require evidence links, and inferred causes remain hypotheses.
- Mutation scores count unique eligible mutants; invalid mutants are excluded and unresolved inconclusive mutants are separately reported. Omit detection rate when the eligible denominator is zero. Agree the final denominator rules before implementation.
- Persistence failure must be reported separately from an already available validation result. Internal diagnostics must not expose secrets.

## Proposed operations and example

| Owner | Operation | Request → response |
| --- | --- | --- |
| Each service | `GET /health` | Service/version/availability, including engine sandbox readiness |
| AI | `POST /v1/analyze` | ProblemSpec, candidate Submission, optional relevant mistakes → AIAnalysis |
| AI | `POST /v1/explain` | ProblemSpec, candidate, deterministic ValidationReport → Explanation array |
| Engine | `POST /v1/validate` | ProblemSpec, candidate, trusted reference selection, strategies, seed, clamped generation/reduction budgets → ValidationReport |
| Engine | `POST /v1/evaluate-suite` | ProblemSpec, trusted reference, mutants, strategies or tests, budgets → MutationReport and referenced reports |
| Backend | `POST /v1/workflows` | Mode and mode-specific payload → WorkflowStatus |
| Backend | `GET /v1/workflows/{workflow_id}` | → WorkflowStatus |
| Backend | `GET /v1/workflows/{workflow_id}/result` | → reports, explanations, explicit persistence state |

All errors use StructuredError. Request envelopes, HTTP status mapping, sync/async execution, timeouts, and cancellation still need team agreement. Frontend calls only backend operations.

Example proposed `POST /v1/analyze` payload (illustrative data, not a live request):

```json
{
  "schema_version": "1.0",
  "request_id": "req-max-001",
  "problem": {
    "problem_id": "array.maximum", "revision": "1", "title": "Maximum element",
    "statement": "Return the largest value in a nonempty integer array.",
    "input_format": "n followed by n whitespace-separated integers",
    "output_format": "One integer: the maximum value",
    "parser_id": "array.integer.v1", "validator_id": "array.maximum.v1",
    "input_schema": {
      "type": "object", "required": ["n", "values"], "additionalProperties": false,
      "properties": {
        "n": {"type": "integer", "minimum": 1, "maximum": 100000},
        "values": {"type": "array", "minItems": 1, "maxItems": 100000,
          "items": {"type": "integer", "minimum": -1000000000, "maximum": 1000000000}}
      }
    },
    "comparator": "tokens",
    "limits": {"time_ms": 1000, "memory_mb": 128, "output_bytes": 1024},
    "samples": [{"stdin": "3\n-5 -1 -3\n", "stdout": "-1\n"}],
    "reference_id": "array.maximum.reference.v1"
  },
  "candidate": {
    "submission_id": "candidate-zero-init", "problem_id": "array.maximum",
    "problem_revision": "1", "language": "cpp17", "role": "candidate",
    "source": "#include <iostream>\nint main(){int n,x,m=0;std::cin>>n;while(n--){std::cin>>x;if(x>m)m=x;}std::cout<<m<<'\\n';}"
  },
  "relevant_mistakes": []
}
```

The installed validator must also check `values.length == n`, which the structural schema above does not express. The IDs and limits in this example are proposed and do not select existing implementations.

Illustrative AIAnalysis response; this is simulated analysis and no provider or execution engine was run:

```json
{
  "schema_version": "1.0", "request_id": "req-max-001",
  "analysis_id": "analysis-max-001", "submission_id": "candidate-zero-init",
  "hypotheses": [{
    "hypothesis_id": "zero-initialization",
    "description": "Initializing the maximum to zero may fail on negative-only arrays.",
    "suspected_approach": "Treating zero as a lower bound for every input"
  }],
  "strategies": [{
    "strategy_id": "negative-only", "kind": "array.negative_only",
    "rationale": "Check a maximum accumulator initialized to zero.",
    "parameters": {"max_length": 3}, "priority": 100, "origin": "ai"
  }],
  "provider": "simulated", "model": "fixture",
  "warnings": ["Illustrative mock analysis; no execution evidence."],
  "created_at": "2026-12-12T00:00:00Z"
}
```

Proposed curated test: `stdin = "1\n-1\n"`, expected reference output `"-1\n"`, expected wrong-candidate output `"0\n"`. These are fixture expectations, not measured execution results. Add reviewed C++17 reference/candidate source and full simulated ValidationReport examples when the team approves the model definitions.

## Risks and next steps

- No current merge conflicts or divergent histories were found. Shared tracker, contract, fixture, and documentation edits are likely integration conflict points once parallel work begins.
- The shared foundation is absent: schema versioning, supported problem families, reference provenance, output comparison rules, verdict semantics, limits, seeds, replay metadata, shrink guarantees, and mutation denominator rules need agreement.
- Bound initial problem support to reviewed formal schemas; arbitrary prose constraints cannot reliably validate generated inputs. Reference failure must produce an inconclusive result. Passing a finite suite must not be labeled mathematical correctness.
- Secure execution is a release dependency. Specify and test compilation and execution isolation, network denial, filesystem restrictions, CPU/memory/process/output/time limits, and cleanup. Fail closed when that runtime is unavailable.
- Keep evidence separate from AI hypotheses and inferred root causes. Reject malformed upstream responses and label every simulated result.
- Proposed sequence: team reviews the contract/fixture proposal; designate a single canonical schema source; pin module dependencies; publish contract-conforming fixtures; each owner implements independently; run early compatibility checks and failure-path integration before reviewed PRs into `main`.
- Proposed fixture library: negative-only maximum, sum overflow, unsorted Two Sum, binary-search boundaries, and duplicate-sensitive counting. Each needs a stable ID, formal constraints, statement and I/O format, samples, reviewed reference C++17, known wrong candidate, and valid expected counterexample.
- Ready to receive Soumik's individual implementation prompt. Starting independent service implementation remains gated on the shared foundation review required by the supplied directive. No runtime tests apply to this documentation-only initialization.
