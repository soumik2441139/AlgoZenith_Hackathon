# Project Tracker: CodeDNA (Hackathon 12th Dec — Holocron)

- **Mode:** Hackathon (Demo-first, time-boxed)
- **Project Name:** CodeDNA — Adversarial Coding Intelligence
- **One-Line Goal:** Challenge programmer solutions with targeted adversarial tests, isolated C++17 validation, counterexample shrinking, and persistent mistake memory.
- **Current Phase:** Phase 3 — Core MVP Happy Path (Mock-integrated full stack ready; awaiting live `ai-service/` and `validation-engine/` wiring)
- **Tech Stack:** Frontend: React + TypeScript + Vite + Tailwind + Monaco + Recharts | Backend: Python + FastAPI + Pydantic + SQLAlchemy | DB: SQLite | AI Service: `localhost:8001` (`soumik`) | Validation Engine: `localhost:8002` (`raunak`)
- **Team Ownership:**
  - Frontend / Backend / Database (`frontend/`, `backend/`, `database/`): Sagnik (`sagnik`)
  - AI Intelligence Service (`ai-service/`): Soumik (`soumik`)
  - Adversarial Validation Engine (`validation-engine/`): Raunak (`raunak`)
- **Links / Ports:** Frontend `http://localhost:5173` | Backend `http://localhost:8000` | AI `http://localhost:8001` | Validation Engine `http://localhost:8002` | Repo: https://github.com/soumik2441139/AlgoZenith_Hackathon.git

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

## Milestones

- [ ] **Phase 1 — Idea, Research & Scope Lock:** Lock 1 killer demo flow + max 3 core features (try `/grill-me`)
- [ ] **Phase 2 — Stack, Repo & Schema Setup:** Scaffold folders, DB/Auth/env, verify local dev server boots
- [ ] **Phase 3 — Core MVP Happy Path:** Primary user journey working end-to-end with real data/API calls
- [ ] **Phase 4 — UI Polish & Live QA:** Polish UI and verify end-to-end flows
- [ ] **Phase 5 — Live Cloud Deploy:** Deploy live URL and smoke-test on a clean browser
- [ ] **Phase 6 — Pitch Slides & 60s Demo Video:** Finalize pitch deck and live/recorded demo walkthrough

## Decisions & Progress Log

- **2026-12-11:** Initialized `hackathon_12thDec` repo with shared `.agents/` (8 agents, 6 skills), `AGENTS.md`, and `PROJECT_TRACKER.md`. Next action: define the hackathon idea, tech stack, and teammate folder split.
