# CodeDNA — API Contracts & Strategy Compatibility

All inter-service HTTP/JSON contracts conform to `schema_version: "1.0.0"`.

- **Machine-readable contract specification:** [`contracts/codedna_contracts_v1.json`](../contracts/codedna_contracts_v1.json)
- **Authoritative backend Pydantic schemas:** [`backend/app/schemas/contracts.py`](../backend/app/schemas/contracts.py)
- **Canonical benchmark catalog:** [`fixtures/problems.json`](../fixtures/problems.json)
- **Strategy compatibility registry:** [`validation-engine/strategy-compatibility.v1.json`](../validation-engine/strategy-compatibility.v1.json)

## 1. Application Backend Endpoints (`/api/v1`)

### Authentication & Identity
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/v1/auth/register` | Create user account (`bcrypt`), issue `HttpOnly` session cookie. |
| `POST` | `/api/v1/auth/login` | Authenticate credentials and issue server-side session cookie. |
| `POST` | `/api/v1/auth/logout` | Revoke active server-side session and clear session cookie. |
| `GET` | `/api/v1/auth/me` | Return current authenticated or anonymous demo actor metadata. |

### Problems, Validation & Learning
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/v1/health` | Liveness and downstream service readiness (`sandbox_ready`, mock flags). |
| `GET` | `/api/v1/capabilities` | Supported languages, size limits, and test count bounds. |
| `GET` | `/api/v1/problems` | List curated and custom problems (reference solutions excluded). |
| `GET` | `/api/v1/problems/{problem_id}` | Fetch single problem metadata and sample cases. |
| `POST` | `/api/v1/problems` | Create a custom problem (authenticated users only). |
| `POST` | `/api/v1/validation/sessions` | Run Programmer Mode analysis and differential validation. |
| `GET` | `/api/v1/validation/sessions/{session_id}` | Retrieve account-scoped session details and counterexample. |
| `GET` | `/api/v1/validation/sessions/{session_id}/results` | Retrieve test execution results for an owned session. |
| `GET` | `/api/v1/validation/sessions/{session_id}/hints` | Retrieve progressive reasoning hints for an owned session. |
| `POST` | `/api/v1/validation/sessions/{session_id}/revalidate` | Re-validate a revised solution linked to the prior submission. |
| `POST` | `/api/v1/test-suites/evaluate` | Run Problem Setter mutation evaluation (up to 25 mutants). |
| `GET` | `/api/v1/test-suites/{session_id}` | Retrieve account-scoped Problem Setter session. |
| `GET` | `/api/v1/test-suites/{session_id}/export` | Export suite report (`format=json\|txt\|md`). |
| `GET` | `/api/v1/history` | List account-scoped validation and mutation history. |
| `GET` | `/api/v1/mistakes` | List account-scoped deduplicated Mistake Memory records. |
| `PATCH` | `/api/v1/mistakes/{mistake_id}` | Update mistake classification or resolution status. |
| `GET` | `/api/v1/dashboard/summary` | Account-scoped analytics separating real vs. simulated runs. |

## 2. Internal Service Interfaces

### AI Intelligence Service (`ai-service`, port `8001`)
- `GET /health` — Service health, provider mode, and fallback status.
- `POST /api/v1/analyze` — Product-compatible assumption analysis, wrong-approach modeling, and allowlisted strategy recommendations.
- `POST /api/v1/explain` — Evidence-grounded root-cause explanation and progressive reasoning hints (never leaks full replacement code).
- Standalone endpoints (`/v1/analyze`, `/v1/explain`, `/v1/hints`, `/v1/model-wrong-approaches`, `/v1/prioritize-strategies`) remain available for direct service testing.

### Validation Engine (`validation-engine`, port `8002`)
- `GET /health` — Service liveness and `sandbox_ready` Docker readiness flag.
- `POST /api/v1/validate` — Constraint-valid test generation, sandboxed C++17 differential execution, and counterexample minimization.
- `POST /api/v1/evaluate-suite` — Sandboxed C++17 mutation testing returning `MutationReport` with `complete`, `inconclusive_mutants`, and nullable `mutation_detection_rate`.

## 3. Strategy Registry & Sampling Cap

### Partial mutation reports

`POST /api/v1/evaluate-suite` returns a typed report for completed or partially executed workflows. An HTTP 200 report with `complete=false` is inconclusive, not a successful validation verdict. Its `error`, matrix, compilation states (including `inconclusive` and `not_attempted`), requested/generated/executed counts, and nullable detection rate are preserved. Transport/capacity failures can still return HTTP errors; the backend preserves valid structured engine error envelopes.

The application persists a partial report with workflow status `partially_completed`, verdict `inconclusive`, and the structured error on the session. Production uses a 120-second worker budget and 150-second backend HTTP timeout; the full-stack integration runner uses these same settings. The 12-second development default can legitimately exhaust its budget before all mutants are compiled.
- All AI strategy recommendations are validated against [`validation-engine/STRATEGIES.md`](../validation-engine/STRATEGIES.md) and [`validation-engine/strategy-compatibility.v1.json`](../validation-engine/strategy-compatibility.v1.json). Unsupported strategies or executable parameters are rejected before reaching the validation engine.
- The validation engine enforces a **2,048-element sampling cap** per generated array input to keep sandbox runs bounded; this is disclosed as bounded adversarial testing rather than exhaustive coverage of full formal maximum constraints (e.g., `N = 10^5`).

## 4. Curated Benchmark Catalog
The five canonical shared benchmarks in [`fixtures/problems.json`](../fixtures/problems.json) are:
1. `max-element-negative` — All-negative input exposing zero-initialization bugs.
2. `array-sum-overflow` — Large values exposing 32-bit signed integer overflow.
3. `two-sum-unsorted` — Unsorted/duplicate inputs exposing sorting or index assumptions.
4. `binary-search-boundary` — Duplicate target elements (`3 5\n5 5 5` reduced counterexample) exposing first-occurrence boundary bugs.
5. `subarray-duplicates` — Duplicate and boundary patterns exposing sliding-window/duplicate-handling flaws.
