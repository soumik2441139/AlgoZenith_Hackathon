# Project Tracker: Hackathon 12th Dec

- **Mode:** Hackathon (Demo-first, time-boxed)
- **Project Name:** _TBD_
- **One-Line Goal:** _TBD — fill in problem, target user, and core demo outcome_
- **Current Phase:** Phase 1 — Idea, Research & Scope Lock
- **Tech Stack:** _TBD (e.g. Frontend + Backend + DB/Auth + AI/APIs + Deploy)_
- **Team Ownership:**
  - Frontend (`frontend/`): _TBD_
  - Backend (`backend/`): _TBD_
  - AI / Integrations / Pitch: _TBD_
- **Links / Ports:** Local: _TBD_ | Repo: https://github.com/soumik2441139/AlgoZenith_Hackathon.git | Live URL: _TBD_

## Active Team Agents & Skills (`.agents/`)

| Type | Name | Status | When to Use |
| :--- | :--- | :--- | :--- |
| Agent | `planner`, `architect` | Active | Phase 1–2 scope, API contracts & DB schema |
| Skill | `orch-build-mvp`, `blueprint` | Active | Phase 1–3 rapid MVP blueprint & feature slices |
| Skill | `frontend-design-direction`, `make-interfaces-feel-better` | Queued | Phase 3–4 polished UI (no generic AI slop) |
| Agent | `build-error-resolver`, `e2e-runner`, `code-reviewer`, `security-reviewer`, `tdd-guide`, `database-reviewer` | Queued | Phase 3–5 bug fixes, E2E checks & pre-deploy review |
| Skill | `frontend-slides`, `investor-materials` | Queued | Phase 6 pitch deck & judge storyline |

## Shared API & Env Contract

- **Required env vars (see `.env.example`):** _TBD_
- **Core endpoints:** _TBD_
- **Validation engine proposal:** Loopback port `8002`, configurable via `CODEDNA_VALIDATION_PORT`. `CODEDNA_SANDBOX_IMAGE` selects the local runner image. The isolated test suite uses `CODEDNA_DOCKER_TESTS`.
- **Validation engine routes:** `GET /health`, `GET /capabilities`, and `POST /v1/{validate-input,generate-tests,validate-solution,minimize-counterexample,evaluate-test-suite}`. Engine-local examples and OpenAPI are ready for team review.
- **Product validation adapter:** `POST /api/v1/validate` and `POST /api/v1/evaluate-suite` match the backend at `ea1276c`. Set `CODEDNA_PRODUCT_WALL_SECONDS` on the engine and a longer `SERVICE_TIMEOUT_SECONDS` on the backend for live mutation runs.

## Milestones

- [ ] **Phase 1 — Idea, Research & Scope Lock:** Lock 1 killer demo flow + max 3 core features (try `/grill-me`)
- [ ] **Phase 2 — Stack, Repo & Schema Setup:** Scaffold folders, DB/Auth/env, verify local dev server boots
- [ ] **Phase 3 — Core MVP Happy Path:** Primary user journey working end-to-end with real data/API calls
- [ ] **Phase 4 — UI Polish & Live QA:** Polish UI and verify end-to-end flows
- [ ] **Phase 5 — Live Cloud Deploy:** Deploy live URL and smoke-test on a clean browser
- [ ] **Phase 6 — Pitch Slides & 60s Demo Video:** Finalize pitch deck and live/recorded demo walkthrough

## Decisions & Progress Log

- **2026-12-11:** Initialized `hackathon_12thDec` repo with shared `.agents/` (8 agents, 6 skills), `AGENTS.md`, and `PROJECT_TRACKER.md`. Next action: define the hackathon idea, tech stack, and teammate folder split.
- **2026-12-12:** Added the standalone validation engine on `feature/validation-engine`. Offline generation and simulated workflow verification run in this checkout. Live C++17 verification requires the local Linux Docker sandbox. The engine's v1 integration proposal is pending team review.
- **2026-12-12:** Fast-forwarded the standalone engine to `raunak`, added the product compatibility adapter, and verified real HTTP fail-closed behavior with Sagnik's backend. A Linux Docker installation is still needed to verify C++ execution and record mutation and reduction evidence.
