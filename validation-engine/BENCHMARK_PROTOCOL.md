# Four-arm strategy benchmark

This procedure measures test-suite usefulness on the shared catalog. The current checkout has no measured four-arm results. Run it after the [Docker release checks](RELEASE_GATE.md) with the same pinned sandbox image and canonical catalog commit.

## Freeze the inputs

For each problem, save the product API strategy arrays as an object keyed by problem ID, for example `{"max-element-negative":{"ai":[...],"personalized":[...]}}`. Save the actual AI suggestions before mistake-based reprioritization as `ai`. Save the final ordered strategy array from the same workflow with a fixed prior mistake history as `personalized`. Preserve IDs and priorities. Record the AI commit, provider, model, and a sanitized mistake-history ID alongside the snapshot. Keep provider credentials and personal history out of the evidence. Omit an arm if genuine recommendations are unavailable. The runner records it as missing.

From `validation-engine/`, with the worker venv and `CODEDNA_SANDBOX_IMAGE` selected as in the runbook:

```bash
python evaluate_strategies.py "$CODEDNA_SHARED_FIXTURES" "$verification_dir/strategy-snapshot.json" --seed 42 --seed 43 --seed 44 --count 8 > "$verification_dir/four-arm-results.json"
```

The four arms are the catalog's ordinary samples, its default deterministic strategies, captured AI recommendations, and captured mistake-personalized recommendations. Each problem and seed uses the same reference, the same catalog mutants, the same Docker image, and the same case budget. The comparison caps all arms at the number of distinct ordinary samples or `--count`, whichever is smaller. It preserves input order. A strategy arm with an unsupported strategy warning or too few unique inputs is reported separately.

Keep the JSON even if the command exits nonzero. A missing or incomplete arm leaves the comparison incomplete.

## Read the report

- Each problem and seed compiles each source once for the comparison. Per-arm runs use four seconds per execution and the same sandbox and comparison rules. The runner caches the reference output for each case in an arm. Reference or infrastructure failures leave the affected comparisons inconclusive.
- Report executable, detected, surviving, compile-invalid, and inconclusive mutants. Detection rate is detected divided by detected plus surviving. A mutant is detected from a verified mismatch, runtime failure, timeout, memory limit, or output limit. The detection rate is null when there are no conclusive mutants.
- Report the first exposing test's position and elapsed candidate-side time to that point, plus total generation, reference, and candidate execution latency. Candidate elapsed time includes sandbox overhead and excludes compilation, reference runs, and reduction. The benchmark uses already-recorded recommendations. Compare AI provider latency separately from test generation.
- The benchmark replays each first failure in the sandbox with the same per-run timeout and a bounded minimization budget. Use the replay's original and reduced complexity tuples, attempts, and stop reason. If the failure category changes on replay, record the reproduction failure and exclude that replay from reduction comparisons.
- Compare results by matching problem and seed. Treat repeated timing runs as observations, because scheduling and container warm-up can affect wall time. Include denominators and all incomplete arms in any summary. No performance or effectiveness claim follows from implementing the procedure.
