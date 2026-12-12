# Project Tracker: Hackathon 12th Dec

- **Mode:** Hackathon (Demo-first, time-boxed)
- **Project Name:** CodeDNA
- **One-Line Goal:** Challenge competitive-programming solutions with constraint-valid adversarial tests, reproducible execution evidence, and minimized counterexamples.
- **Current Phase:** AI Intelligence Service (`ai-service/`) implemented, tested, reviewed, and ready for PR on `soumik`; awaiting validation-engine and backend integration.
- **Tech Stack:** Proposed: React/TypeScript/Vite/Tailwind frontend; Python/FastAPI/Pydantic services; SQLite; isolated C++17 execution; Pytest/Vitest/Playwright. No dependencies installed or pinned yet.
- **Team Ownership:**
  - Soumik (`soumik`): `ai-service/`, AI intelligence and architecture.
  - Raunak (`raunak`): `validation-engine/`, deterministic adversarial validation and isolated execution.
  - Sagnik (`sagnik`): `frontend/`, `backend/`, `database/`, product and integration.
  - Shared contracts and fixtures: coordinated team review required before adoption.
- **Links / Ports:** No running services. Proposed loopback ports: frontend 5173, backend 8000, AI 8001, validation 8002. Repo: https://github.com/soumik2441139/AlgoZenith_Hackathon.git | Live URL: none.

## Active Team Agents & Skills (`.agents/`)

| Type | Name | Status | When to Use |
| :--- | :--- | :--- | :--- |
| Agent | `planner`, `architect` | Active | Phase 1–2 scope, API contracts & DB schema |
| Skill | `orch-build-mvp`, `blueprint` | Active | Phase 1–3 rapid MVP blueprint & feature slices |
| Skill | `frontend-design-direction`, `make-interfaces-feel-better` | Queued | Phase 3–4 polished UI (no generic AI slop) |
| Agent | `build-error-resolver`, `e2e-runner`, `code-reviewer`, `security-reviewer`, `tdd-guide`, `database-reviewer` | Queued | Phase 3–5 bug fixes, E2E checks & pre-deploy review |
| Skill | `frontend-slides`, `investor-materials` | Queued | Phase 6 pitch deck & judge storyline |

## Shared API & Env Contract

- **Required env vars (see `ai-service/.env.example`):** `AI_ENABLED`, `USE_MOCK_AI`, `AI_PROVIDER`, `AI_MODEL`, `AI_API_KEY`, `AI_BASE_URL`, `AI_SERVICE_PORT` (default `8001`), `AI_TIMEOUT_SECONDS`, `AI_MAX_RETRIES`, `AI_MAX_OUTPUT_TOKENS`
- **Core endpoints (`ai-service/`, port `8001`):** `GET /health`, `GET /capabilities`, `POST /v1/analyze`, `POST /v1/model-wrong-approaches`, `POST /v1/explain`, `POST /v1/hints`, `POST /v1/prioritize-strategies`
- **Contract status:** No existing schemas, fixtures, or `.env.example`. See `docs/INITIALIZATION.md` for proposals; these are not approved or implemented interfaces.
- **Branch policy for CodeDNA:** Use the existing teammate branches per the initialization directive; do not create `feat/*` branches, develop on `main`, or merge without team authorization. This supersedes the generic branch guidance for this task.

## Milestones

- [ ] **Phase 1 — Idea, Research & Scope Lock:** Lock 1 killer demo flow + max 3 core features (try `/grill-me`)
- [ ] **Phase 2 — Stack, Repo & Schema Setup:** Scaffold folders, DB/Auth/env, verify local dev server boots
- [ ] **Phase 3 — Core MVP Happy Path:** Primary user journey working end-to-end with real data/API calls
- [ ] **Phase 4 — UI Polish & Live QA:** Polish UI and verify end-to-end flows
- [ ] **Phase 5 — Live Cloud Deploy:** Deploy live URL and smoke-test on a clean browser
- [ ] **Phase 6 — Pitch Slides & 60s Demo Video:** Finalize pitch deck and live/recorded demo walkthrough

## Decisions & Progress Log

- **2026-12-12 (AI Service Delivery):** Implemented standalone `ai-service/` on branch `soumik` (Modules A–L, OpenAI-compatible provider + Mock provider + deterministic fallback, security guards, shared v1 schemas, 5-problem benchmark fixtures, 27 automated tests [26 pass, 1 opt-in live test skipped], quality evaluation harness, standalone Demos A–E, and security/code review remediation). Ready for reviewed PR into `main`.
- **2026-12-12:** Completed repository discovery on `soumik` (Soumik: AI service/architecture). Fetched origin: `main`, `soumik`, `raunak`, and `sagnik` all point to `4f4ab30`; no divergence or merge required. Inspected root instructions, tracker, README, ignore rules, planner and architect definitions, and agent/skill inventories. Prepared initialization and shared-foundation proposals in `docs/INITIALIZATION.md`. Team approval and individual subsystem prompt remain pending; no service implementation or runtime verification performed.
- **2026-12-11:** Initialized `hackathon_12thDec` repo with shared `.agents/` (8 agents, 6 skills), `AGENTS.md`, and `PROJECT_TRACKER.md`. Next action: define the hackathon idea, tech stack, and teammate folder split.
