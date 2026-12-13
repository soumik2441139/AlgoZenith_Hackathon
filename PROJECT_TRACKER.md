# Project Tracker: CodeDNA (Holocron Hackathon)

- **Mode:** Hackathon (Demo-first, evidence-grounded, fail-closed)
- **Project Name:** CodeDNA — Adversarial Coding Intelligence
- **Tagline:** *Don't let AI solve your problem. Let it challenge your solution.*
- **Philosophy:** AI hypothesizes. Our engine verifies. The programmer learns.
- **Current Phase:** Phase 1 Engineering Stabilization (`refactor/production-foundation`) — real bcrypt/HttpOnly session auth, CSRF/rate-limiting, SQLite WAL + short transactions, validation integrity fixes, frontend race guards, GitHub Actions CI/CD + GHCR, and production documentation.
- **Decisions & Progress Log (Latest):**
  - **2026-12-13 (Phase 1 Stabilization):** Audited `ec7d230` (found FK crash & spoofing in `X-Profile-ID`, `None -> 0.0` mutation rate coercion, stale session states on outage, and same-problem/ProblemSetter race conditions). Implemented server-side auth (`UserAccount`/`UserSession`), CSRF & rate limiting, SQLite WAL + failure recovery, frontend race guards + minimal auth modal, permanent regression tests, and `.github/workflows/ci.yml` + `deploy-azure.yml` on `refactor/production-foundation`.
- **Tech Stack:**
  - **Frontend (`frontend/`):** React 18, TypeScript, Vite, Tailwind CSS, Nginx (port `5173` dev / `8080` prod)
  - **Backend (`backend/`, `database/`):** Python, FastAPI, Pydantic v2, SQLAlchemy + SQLite (port `8000`)
  - **AI Intelligence Service (`ai-service/`):** Python, FastAPI, Pydantic v2, HTTPX OpenAI-compatible provider + Mock + Deterministic Fallback (port `8001`)
  - **Adversarial Validation Engine (`validation-engine/`):** Python, FastAPI, Pydantic v2, isolated Docker C++17 sandbox (port `8002`)
- **Team Ownership:**
  - **Soumik (`soumik`):** `ai-service/`, master architecture, `main` integration, and Microsoft Azure deployment.
  - **Raunak (`raunak`):** `validation-engine/`, deterministic adversarial generation, isolated C++17 execution, minimization, and mutation testing.
  - **Sagnik (`sagnik`):** `frontend/`, `backend/`, `database/`, canonical `contracts/codedna_contracts_v1.json`, `fixtures/problems.json`, and product orchestration.
- **Links / Ports:** Local: Frontend `5173`, Backend `8000`, AI `8001`, Validation `8002` | Repo: https://github.com/soumik2441139/AlgoZenith_Hackathon.git | Live URL: _Pending Azure deployment authorization_

## Shared API & Env Contract

- **Canonical Contract Source of Truth:** `contracts/codedna_contracts_v1.json` (`schema_version = "1.0.0"`) and `fixtures/problems.json` (5 curated C++17 benchmarks; `binary-search-boundary` reduced fixture corrected to `3 5 / 5 5 5` in `8d93862`, pending Docker sandbox replay for Issue #1).
- **Required env vars:** See `.env.example`, `.env.prod.example`, and `ai-service/.env.example` (zero secrets committed).
- **Service Endpoints:**
  - Backend (`8000`): `/api/v1/health`, `/api/v1/services/status`, `/api/v1/problems`, `/api/v1/sessions`, `/api/v1/test-suites/evaluate`, `/api/v1/mistakes`
  - AI Service (`8001`): `GET /health`, `GET /capabilities`, `POST /api/v1/analyze`, `POST /api/v1/explain`, plus standalone `/v1/*`
  - Validation Engine (`8002`): `GET /health`, `GET /capabilities`, `POST /api/v1/validate`, `POST /api/v1/evaluate-suite`, plus standalone `/v1/*`

## Milestones

- [x] **Phase 1 — Idea, Research & Scope Lock:** Locked CodeDNA (Problem Statement IV) with 5 shared C++17 benchmarks.
- [x] **Phase 2 — Independent Subsystem Implementations:** Completed `frontend/`+`backend/`+`database/` (`sagnik`), `validation-engine/` (`raunak`), and `ai-service/` (`soumik`).
- [x] **Phase 3 — Master Integration Branch (`integration/codedna-rc1`):** Merged all three branches cleanly with zero code conflicts; reconciled contracts, production Compose, README, and Azure deployment guide.
- [ ] **Phase 4 — Live Release Gate Verification:** Run Docker C++17 sandbox suite (`validation-engine/RELEASE_GATE.md`), verify Issue #1 (`3 5 / 5 5 5`), and run opt-in live LLM provider check with local `AI_API_KEY`.
- [ ] **Phase 5 — Controlled `main` Merge & Azure Deployment:** Soumik reviews PRs into `main` and deploys App VM + Private Worker VM on Microsoft Azure.

## Decisions & Progress Log

- **2026-12-12 (Master Integration):** Created `integration/codedna-rc1` from `origin/main` (`4f4ab30`) and merged `origin/sagnik` (`8d93862`), `origin/raunak` (`613b9ef`), and `soumik` (`db1f69f`). Only `PROJECT_TRACKER.md` required merge reconciliation.
- **2026-12-12 (Subsystem Deliveries):** Sagnik delivered product UI/backend/SQLite/Playwright E2E + Issue #1 binary-search fixture fix (`8d93862`); Raunak delivered standalone & product-compatible validation engine + `RELEASE_GATE.md` (`613b9ef`); Soumik delivered standalone & product-compatible AI Intelligence Service + Azure Dockerfile (`db1f69f`).
