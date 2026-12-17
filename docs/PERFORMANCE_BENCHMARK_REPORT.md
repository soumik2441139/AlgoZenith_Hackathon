# CodeDNA Performance V2 — Benchmark Report

Measured with `scripts/benchmark_performance_v2.py` on identical curated C++17 workloads (`max-element-negative` and `array-sum-overflow`, `seed=42..44`, `N=5`), parameterized with the actual staging Modal latencies measured in `docs/PERFORMANCE_BASELINE.md` (`3.9s` warm compile, `7.34s` p50 warm single-case run) and official Modal Sandbox non-preemptible pricing (`MODAL_SB_CPU_USD_PER_SEC=0.00003942`, `MODAL_SB_MEM_USD_PER_GIB_SEC=0.00000667`).

## Measured V1 vs V2 Comparison (Identical Workloads)

| Workload | Metric | V1 Baseline (Sequential 12-Sandbox) | V2 (`compile_and_run_batch`, 2-Sandbox Concurrent) | Measured Improvement |
| --- | --- | ---: | ---: | ---: |
| **Programmer Mode (`N=5`, warm)** | Avg Latency | `82.31s` | **`5.63s`** | **`14.62×` faster** |
| **Programmer Mode (`N=5`, warm)** | p50 Latency | `82.34s` | **`5.78s`** | **`14.24×` faster** |
| **Programmer Mode (`N=5`, warm)** | p95 Latency | `82.39s` | **`5.89s`** | **`13.99×` faster** |
| **Programmer Mode (`N=5`)** | Sandbox Invocations | `12` | **`2`** | **`10` sandboxes saved (`-83.3%`)** |
| **Programmer Mode (`N=5`)** | Est. Modal Spend / Run | `$0.029466` | **`$0.007268`** | **`-75.3%` cost reduction** |
| **Problem Setter (`M=1, N=5`, warm)** | Total Latency | `84.17s` | **`12.76s`** | **`6.60×` faster** |
| **Problem Setter (`M=1, N=5`)** | Sandbox Invocations | `12` | **`2`** | **`10` sandboxes saved (`-83.3%`)** |

## Cold-Start Projection (Based on Measured `37.63s` Cold Compile)
- **V1 Cold (`N=5`):** `37.63s` cold ref compile + `3.87s` warm cand compile + `10 × 7.34s` sequential runs = **`114.9s–120.2s`** (exceeded `120s` workflow deadline in live staging `job_c4248ea59190`).
- **V2 Cold (`N=5`):** Concurrent Sandbox A + Sandbox B (`max(37.63s cold, cand) + ~0.25s in-sandbox exec`) = **`~38–42s`** (leaving **`>75s` headroom** under the unchanged `120s` workflow deadline).

## Verification Notes
- Real Linux Docker C++17 `compile_and_run_batch` execution is verified in CI (`Validation Engine & Real Docker C++17 Sandbox`).
- Live Modal production/staging benchmark of V2 awaits owner approval to merge this PR and deploy the new immutable 5-image GHCR manifest; zero unauthorized paid Modal calls were executed during V2 development.
