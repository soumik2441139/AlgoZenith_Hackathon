# Validation engine talking points

| Topic | Presentation explanation |
| --- | --- |
| Why samples miss bugs | In the shared maximum-element problem, a candidate that initializes its maximum to zero can pass samples containing a positive value. Every valid all-negative array exposes that assumption. |
| How tests are generated | Named strategies change the shape and values of inputs within formal bounds. For maximum element, `all_negative` tries strictly negative values. The same seed, spec, ordered strategies, and engine version reproduce the generated case order. |
| How constraints are enforced | The parser checks declared lengths, ranges, sorting, distinctness, and any target fields before an input reaches a program. A candidate cannot be blamed for behavior on an out-of-domain test. |
| How differential testing works | Run the trusted reference and candidate against the same stdin, then compare their output tokens. A failed reference leaves the case inconclusive. |
| How minimization works | Try smaller legal inputs and rerun both programs. Accept a candidate reduction only if it preserves the observed failure category. A controlled-runner example reduced `[-5, -8, -6, -20]` to `[-1]`. That result is simulated. |
| How mutation testing works | Each deliberately faulty submission is a mutant. The matrix records which inputs expose each runnable mutant. Compilation-invalid sources and inconclusive runs are reported separately. |
| How offline execution works | The engine processes named strategies and JSON input. Generation, comparison, and reduction can run independently of an AI provider. AI supplies strategy recommendations over the documented contract. |
| What the sandbox does | Each compile or run uses a fresh non-root, network-disabled Docker container with bounded resources and temporary storage. This limits access and blast radius. The host kernel and local Docker daemon remain trusted. |

For a source-derived example, the shared binary-search candidate should return index 1 for `3 5\n5 5 5`, while the first-occurrence reference should return 0. The current catalog’s two-element reduction produces 0 from both programs. The authoritative correction and live replay are pending in [issue #1](https://github.com/soumik2441139/AlgoZenith_Hackathon/issues/1).

The current engine supports C++17 and bounded declarative input layouts. Product array generation samples at most 2,048 elements. Results depend on reference correctness, test coverage, and execution budgets. Passing a finite suite does not prove correctness. The latest actual backend-to-engine smoke check exercised the unavailable-sandbox path. The [release gate](RELEASE_GATE.md) requires real Docker execution before the team presents positive end-to-end evidence.
