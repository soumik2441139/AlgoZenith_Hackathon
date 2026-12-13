# CodeDNA — System Architecture

CodeDNA is an adversarial testing and offline C++17 solution validation platform built on a strict separation of authority:

> **AI hypothesizes. The deterministic engine verifies. The programmer learns.**

## 1. Service Topology

CodeDNA consists of four loosely coupled components communicating over versioned HTTP/JSON contracts (`schema_version: "1.0.0"`):

```
Browser (React / Vite SPA)
    │  Same-origin HTTPS (/api/v1/*)
    ▼
Frontend Reverse Proxy (Nginx :80 / :443)
    │
    ▼
Application Backend (FastAPI :8000, SQLite WAL)
    ├──▶ AI Intelligence Service (FastAPI :8001, private network)
    └──▶ Validation Engine (FastAPI :8002, private Linux Docker worker)
             └──▶ Isolated C++17 Sandbox Containers (codedna-sandbox:local)
```

### Component Responsibilities

| Component | Directory | Responsibility | Isolation / Authority |
| :--- | :--- | :--- | :--- |
| **Frontend SPA** | [`frontend/`](../frontend/) | Programmer Mode, Problem Setter Mode, Mistake Memory, History, Dashboard, Settings, and session authentication UI. | Static bundle served by Nginx; never holds secrets or talks directly to AI/Validation services. |
| **Application Backend** | [`backend/`](../backend/) & [`database/`](../database/) | Orchestrates Programmer and Problem Setter workflows, owns user accounts/sessions, persists submissions/sessions/mistakes in SQLite (WAL), enforces CSRF and rate limits. | Sole owner of persistent application state; fails closed when real validation is unavailable. |
| **AI Intelligence Service** | [`ai-service/`](../ai-service/) | Analyzes problem statements and candidate code, detects algorithmic assumptions, models likely wrong approaches, recommends allowlisted adversarial strategies, generates evidence-grounded explanations and progressive hints, and prioritizes based on mistake history. | Stateless; supports OpenAI-compatible providers (`openai`, `groq`, `ollama`) with automatic deterministic rule-based fallback. Never executes C++ code. |
| **Validation Engine** | [`validation-engine/`](../validation-engine/) | Generates constraint-valid inputs from formal problem schemas, compiles C++17 reference and candidate programs inside isolated containers, runs differential testing, shrinks counterexamples, and evaluates mutation suites. | Authoritative source of execution verdicts. Runs on a Linux host with a local Docker daemon; never shares its Docker socket with application containers. |

## 2. Core Workflows

### Programmer Mode (`POST /api/v1/validation/sessions`)
1. **Persist Initial State (Short DB Transaction):** Backend validates payload size, resolves authenticated or isolated anonymous actor, creates `SubmissionRecord` and `ValidationSession` (`status: analyzing`), and commits before any remote call.
2. **AI Hypothesis & Strategy Recommendation:** Backend queries `ai-service` (`POST /api/v1/analyze`) with the problem spec, candidate code, and the user's prior unresolved mistake patterns. If AI is disabled or unavailable, deterministic strategies are used.
3. **Deterministic Adversarial Execution:** Backend invokes `validation-engine` (`POST /api/v1/validate`). The engine generates constraint-valid tests (respecting the 2,048-element sampling cap), compiles reference and candidate C++17 binaries in isolated containers, runs differential comparisons, and shrinks the first failing input when enabled.
4. **Evidence-Grounded Explanation & Persistence (Short DB Transaction):** Backend requests an explanation and progressive hints (`POST /api/v1/explain`) grounded in the verified counterexample, persists `AIAnalysisRecord`, `TestResultRecord` rows, and deduplicated `MistakeEntity` records (excluding simulated runs from verified learning history), and marks the session complete.

### Problem Setter Mode (`POST /api/v1/test-suites/evaluate`)
1. Backend persists an initial `problem_setter` session and commits.
2. Backend collects adversarial strategies and sends the reference solution + up to 25 mutants to `validation-engine` (`POST /api/v1/evaluate-suite`).
3. The engine compiles each mutant, executes the adversarial suite, and returns a structured `MutationReport` including `complete`, `inconclusive_mutants`, `mutation_detection_rate_available`, and nullable `mutation_detection_rate`.
4. Incomplete or zero-conclusive runs are explicitly classified as `inconclusive` / `partially_completed` rather than successful validation.

## 3. Data & Verification Invariants
- **No fabricated verification:** Simulated results (`is_simulated: true`, `data_source: "mock"`) are strictly separated from real sandbox executions (`is_simulated: false`, `data_source: "real"`).
- **Consistent counterexample provenance:** Displayed expected and actual outputs always correspond to the exact input executed in the same run.
- **No mathematical proof claims:** Passing finite adversarial test suites is always reported as `no_failure_found`, never as a proof of correctness.

## 4. Related Documentation
- [API Contracts & Strategy Registry](API_CONTRACTS.md)
- [Security Architecture](SECURITY_ARCHITECTURE.md)
- [Production Foundation (Phase 1)](PRODUCTION_FOUNDATION.md)
- [Database Migration Plan](DATABASE_MIGRATION_PLAN.md)
- [CI/CD Pipeline](CI_CD.md)
- [Deployment & Rollback](DEPLOYMENT.md)
- [Known Limitations](KNOWN_LIMITATIONS.md)
