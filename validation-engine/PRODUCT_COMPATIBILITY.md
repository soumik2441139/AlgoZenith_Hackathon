# Product integration at `ea1276c`

The source of truth for product requests is Sagnik’s `backend/app/adapters/service_adapters.py`. The response models are in `backend/app/schemas/contracts.py`. The validation engine serves both contracts on loopback. Product compatibility lives in the adapter, with shared files owned by Sagnik.

| Area | Product expects | Standalone engine | Alignment |
| --- | --- | --- | --- |
| Routing | `GET /health`, `POST /api/v1/validate`, `POST /api/v1/evaluate-suite` | Health and capabilities plus `POST /v1/validate-solution`, `/v1/evaluate-test-suite` | Added both product POST routes. Kept standalone input checks, generation and minimization. |
| Problem and constraints | `problem_id`, `formal_schema`, prose `constraints` | Ordered typed fields, explicit dependent lengths, comparator | Translate three declarative array layouts. Prose is informational. Only allowed named schema fields have operational effects. |
| Sources | Reference and candidate strings, or structured mutant objects | Typed submissions with an ID, `cpp17` language and source | Adapt at the wire boundary. No HTTP adapter changes required. |
| Strategies | `strategy_id`, name, description, metadata, `parameters`. Priority 1 runs first. | ID and numeric priority. Larger priorities run first. | Map IDs and priority conventions. Reject nonempty parameters on supported strategies. Unknown IDs produce diagnostics and use deterministic defaults if no supported strategy remains. |
| Limits | Validation lets users request 5–200 tests. Mutation allows 5–100. HTTP adapter defaults to 15 s and forwards no workflow budget. | Up to 32 generated cases and 10 mutants per request. Per-process and workflow deadlines. | Clamp requested case counts to 32 visibly. Product workflows use a 12 s engine budget by default. Pair a longer `CODEDNA_PRODUCT_WALL_SECONDS` with a larger `SERVICE_TIMEOUT_SECONDS` for local Docker workloads. |
| Validation result | Product verdict, flat counters, result rows and runtime info | Case and verification records with separate reference and candidate statuses | Project actual results into product enums, keeping run diagnostics and timing. Counts reflect attempts. Missing sandbox maps to infrastructure failure with zero execution. |
| Case and reduction | Stable test ID, stdin and nested input reduction | Hash-based case ID with both executions and a typed reduction score | Preserve the generated test ID. A reduction row pairs the reduced stdin with outputs from that same execution. The nested object carries both inputs, and the native report carries both sets of outputs and the reduction ranking. |
| Mutation | Per-mutant metadata, detection counts, matrix and percentage | Explicit detected, surviving, compile-invalid and inconclusive dispositions | Map matrix rows from observed executions. Incomplete product evaluations return a structured 503 because the current backend records every accepted result as completed. The standalone API retains partial evidence. |
| Errors and simulation | Error service, code, message and retryability. Explicit simulation indicators. | Engine-local errors and Docker replay identity | Product errors name `validation-engine`. Production Docker requests report real mode, with no positive evidence for a failed runner. Controlled simulations are marked as simulated. |

## Shared benchmark identifiers

Product requests preserve `max-element-negative`, `array-sum-overflow`, `two-sum-unsorted`, `binary-search-boundary`, and `subarray-duplicates`. The standalone showcase keeps its own fixture IDs. In particular, standalone `binary-search` and `count-distinct` specify different computations from product first-occurrence binary search and count-subarrays-with-sum-K. Loading the original product catalog for benchmarking avoids substituting the showcase programs or constraints.

The catalog declares lengths up to 100,000. The product adapter exercises the valid subset up to 2,048 so bounded generation and reduction remain practical. This leaves large-input behavior outside this integration check. Propose a formal, independent generation size limit and explicit `target_min`/`target_max` in the shared schema. For subarray targets, the current fallback uses the bounded element range because the fixture gives no target limits.

The listed binary-search reduction `2 5\n5 5` returns index 0 in both programs. `3 5\n5 5 5` preserves the failure and returns 1 in the flawed program. The `m_miss_last` mutant is a useful surviving control because its last candidate is checked after the loop. Some catalog complexity values differ from input lengths, so runtime reports recompute their own metrics. The signed 32-bit sum mutant invokes C++ signed overflow. The catalog's wraparound value is an oracle assumption and live output must be measured.

Proposed product updates for team review:

- Add `inconclusive` to mutant summaries, distinguish unavailable compilation from a compiler rejection, add an explicit partial-run indicator, and permit a null detection rate when no mutants received a conclusive disposition.
- Propagate an execution budget from the product request, preserve partial diagnostic codes through the HTTP adapter, and use `details.sandbox_ready` when displaying execution readiness. Transport can be reachable while the sandbox is unavailable.
- Correct the binary-search reduced sample and clarify the subarray target limits in the shared catalog.

## Run the product smoke test

Start the engine from `validation-engine/` with `CODEDNA_PRODUCT_WALL_SECONDS=120` and `python -m app serve`. In the product checkout set `VALIDATION_ENGINE_URL=http://127.0.0.1:8002`, `USE_MOCK_VALIDATION=false`, `USE_MOCK_AI=true`, and `SERVICE_TIMEOUT_SECONDS=200`. Start the backend with its documented `python -m uvicorn backend.app.main:app --port 8000`. Submit the catalog's flawed source in Programmer Mode and its mutant set in Problem Setter Mode. Check `data_source`, `is_simulated`, verdicts, and execution counters before interpreting evidence.

Use the longer paired budgets for live mutation runs. In a clock-controlled test, the default 12 s engine budget could not complete 25 cases across a reference and two mutants, even at 200 ms per execution. The product adapter currently surfaces that incomplete evaluation as service unavailability.

For isolated shared-catalog evidence, run from `validation-engine/` after building the Docker image:

```powershell
python -m app benchmark ..\fixtures\problems.json --seed 42 --count 8 --wall-seconds 120
```

Point the command at the exported product catalog if it has yet to land on your checkout. The JSON includes actual inputs, outputs, sample comparisons, elapsed time to first verified failure, mutant case coverage, and reduction attempts and budget status. A nonzero exit code signals an incomplete benchmark.
