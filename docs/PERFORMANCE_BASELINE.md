# CodeDNA Performance Baseline (V1 — Commit `75463cf`)

This document records the measured pre-V2 execution baseline of CodeDNA before implementing the Performance V2 integrated architecture (`feature/codedna-performance-v2`).

## 1. Baseline Architecture (V1)

In V1 (`75463cf6f66e582c471e412ea2819a13440232d1`), every compilation and every individual test-case run creates a separate ephemeral sandbox sequentially:

- **Programmer Mode (`N` tests, no minimization):** `2` compile sandboxes + `2N` sequential run sandboxes = **`2 + 2N` sandboxes** (`12` sandboxes for `N = 5`, `42` sandboxes for `N = 20`).
- **Problem Setter Mode (`M` mutants, `N` tests):** `1 + M` compile sandboxes + `(1 + M) * N` sequential run sandboxes = **`(1 + M)(1 + N)` sandboxes** (`12` sandboxes for `M = 1, N = 5`; `36` sandboxes for `M = 5, N = 5`).
- **Counterexample Minimization:** Runs synchronously inside the validation request before returning the initial verified verdict, adding up to `2 * reduction_attempts` sequential sandboxes on the critical path.

## 2. Measured Live Staging Modal Baseline (`codedna-staging-rg`, Central India → Modal gVisor)

Extracted directly from Neon `execution_spend_reservations` and `async_jobs` on `75463cf` (`AI_ENABLED=false`):

| Workload | Job ID | Mode | Cold/Warm | Sandboxes | Wall Time | Tests Executed | Modal Spend (USD) | Outcome |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `max-element-negative` (`N=5`) | `job_c4248ea59190` | Programmer | Cold | `9` *(capped at 120s)* | `120.2s` | `3–4 / 5` | `$0.024628` | `partially_completed` (`verified_failure_found`) |
| `array-sum-overflow` (`M=1, N=5`) | `job_70e96da342a2` | Problem Setter | Warm | `12` | `76.6s` | `5 / 5` | `$0.031994` | `completed` (`100%` detected) |
| `max-element-negative` (`N=5`, live browser) | `job_ca41589010cc` | Programmer | Warm | `12+` | `163.0s` *(incl. queue + reduction)* | `5 / 5` | `~$0.038` | `completed` (`verified_failure_found`) |
| `array-sum-overflow` (`M=3, N=5`, live browser) | `job_0e774021537f` | Problem Setter | Warm | `27` *(capped)* | `157.2s` *(incl. queue)* | partial | `~$0.065` | `partially_completed` |

### Per-Invocation Phase Breakdown (`job_c4248ea59190` — Cold Programmer Mode)

- `idx 1` Cold Reference Compile (first image pull of `@sha256:99b622...`): **`37.63s`**
- `idx 2` Warm Candidate Compile: **`3.87s`** (`9.7×` faster once image cached)
- `idx 3–9` 7 Sequential Single-Case `run()` Sandboxes: `6.86s`, `7.82s`, `16.93s`, `17.60s`, `8.37s`, `8.65s`, `12.0s` (hit `120.0s` `CODEDNA_PRODUCT_WALL_SECONDS` workflow deadline)
- **Measured per-run latency stats (18 warm `run()` invocations across `job_c4248ea59190` & `job_70e96da342a2`):**
  - **p50:** `7.34s` per single test-case sandbox
  - **p95:** `16.93s` per single test-case sandbox
  - **Average:** `8.31s` per single test-case sandbox
  - **Effective throughput:** `~0.04–0.065 tests/sec`
  - **Cleanup failures:** `0`

## 3. Root Bottlenecks Identified

1. **Sandbox-per-testcase overhead:** Over `95%` of total wall-clock time is remote Modal sandbox creation, base64 ELF binary transfer over `stdin`, and gRPC `wait()`/`read()` overhead — NOT C++ execution (`< 5ms` per test).
2. **Sequential Reference → Candidate execution:** Reference and Candidate are compiled and executed serially instead of concurrently in two independent isolated sandboxes.
3. **Blocking counterexample minimization:** Minimization runs inline before returning the initial verified failure to the user.
4. **Redundant generation & no validation profiles:** No canonical input deduplication metadata or `FAST` vs `THOROUGH` validation profiles.

## 4. V2 Engineering Targets

| Metric | V1 Baseline (`N=5` Programmer) | V2 Target |
| --- | ---: | ---: |
| Ordinary Modal sandbox invocations | `12` (`2` compile + `10` run) | **`2`** (Sandbox A Ref + Sandbox B Cand) |
| Compilations per solution | `1` (separate sandbox) | **`1`** (inside same batch sandbox) |
| Reference / Candidate execution | Sequential | **Concurrent** (2 isolated sandboxes) |
| Blocking minimization delay | Inline (`+10–40s`) | **`0s`** (asynchronous background job) |
| Duplicate testcases | Partially deduplicated | **100% normalized-hash deduplicated** |
| Cross-sandbox filesystem sharing | `0` | **`0`** (preserved) |
| Cleanup failures / unaccounted spend | `0` | **`0`** (preserved) |
