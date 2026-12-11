# Hackathon 12th Dec — Shared Team Agent Rules

This file is automatically loaded by Antigravity for every teammate who clones this repo.

## 1. Shared Agents & Skills (`.agents/`)
- **Team Specialist Agents (`.agents/agents/`):** `planner`, `architect`, `build-error-resolver`, `code-reviewer`, `security-reviewer`, `e2e-runner`, `tdd-guide`, `database-reviewer`.
- **Team Hackathon Skills (`.agents/skills/`):** `orch-build-mvp`, `blueprint`, `frontend-design-direction`, `make-interfaces-feel-better`, `frontend-slides`, `investor-materials`.
- **Save credits & tokens:** Only read a skill or spawn a specialist agent when the task genuinely calls for it or when the user asks for it. Do not run unprompted reviews after tiny edits.

## 2. Project Source of Truth (`PROJECT_TRACKER.md`)
- Always check `PROJECT_TRACKER.md` at the repo root before making architectural or API changes.
- Update `PROJECT_TRACKER.md` whenever a milestone is completed, an API endpoint/schema changes, or a new port/env var is added so teammates' agents stay in sync after `git pull`.

## 3. Team Collaboration & Anti-Conflict Rules
- **Branch per teammate / feature:** Work on `feat/<area>` (e.g. `feat/frontend`, `feat/backend`, `feat/ai`) and merge to `main` frequently (every 1–2 hours).
- **Never commit secrets:** Keep API keys in `.env` (gitignored) and document required variable names in `.env.example`.
- **Demo-first hackathon priority:** Always keep `main` runnable end-to-end with real data over static mocks.
