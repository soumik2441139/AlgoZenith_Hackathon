# CodeDNA

**Don't let AI solve your problem. Let it challenge your solution.**

CodeDNA is an adversarial test design and offline C++17 solution validation platform. Instead of immediately rewriting a programmer's code, CodeDNA models likely algorithmic assumptions, recommends targeted adversarial test strategies, executes candidate and reference C++17 solutions inside isolated Docker sandboxes, minimizes failing counterexamples, explains observed failures from verified execution evidence, and guides learners with progressive reasoning hints.

> **Core Engineering Principle:** *AI hypothesizes. The deterministic engine verifies. The programmer learns.*

---

## Core Capabilities

- **Programmer Mode:** Submit C++17 solutions against curated or custom problems, receive AI-hypothesized algorithmic weaknesses and targeted strategies, run deterministic differential tests in an isolated Docker sandbox, inspect minimized counterexamples, follow progressive non-spoiling hints, and revalidate revisions.
- **Problem Setter Mode:** Evaluate an adversarial test suite against a reference solution and up to 25 mutants, inspect the per-test detection matrix, distinguish inconclusive or partial runs honestly, and export reports (`JSON`, `TXT`, `Markdown`).
- **Evidence-Linked Mistake Memory:** Deduplicates recurring failure fingerprints per user account, keeps simulated runs strictly separate from verified learning history, and prioritizes adversarial strategies targeting past weaknesses.
- **Server-Side Authentication & Isolation:** `bcrypt` password hashing, 256-bit opaque `HttpOnly` session cookies, CSRF origin validation, sliding-window rate limiting, and isolated anonymous demo sessions.
- **Deterministic Fallback & Honest Verdicts:** Operates without external LLM credentials using a rule-based fallback engine; never reports incomplete runs as success or finite test passes as mathematical proof of correctness.

---

## Architecture Overview

```
React + TypeScript SPA (frontend/, Nginx)
        │  /api/v1/*
        ▼
Application Backend (backend/ + database/, FastAPI + SQLite WAL :8000)
   ├──▶ AI Intelligence Service (ai-service/, FastAPI :8001)
   └──▶ Validation Engine (validation-engine/, FastAPI :8002)
            └──▶ Isolated C++17 Docker Sandbox (codedna-sandbox:local)
```

For full architectural details, see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Technology Stack

| Layer | Stack |
| :--- | :--- |
| **Frontend** | React 18, TypeScript, Vite, Tailwind CSS, TanStack Query, Nginx |
| **Application Backend** | Python 3.11+, FastAPI, Pydantic v2, SQLAlchemy 2, SQLite (WAL), `bcrypt` |
| **AI Intelligence Service** | Python 3.11+, FastAPI, OpenAI-compatible HTTPX client (OpenAI / Groq / Ollama) + deterministic rule-based fallback |
| **Validation Engine** | Python 3.11+, FastAPI, Docker Engine (`g++` C++17 in non-root, `--network=none`, `--read-only` containers) |
| **CI/CD** | GitHub Actions, Docker BuildKit, GitHub Container Registry (GHCR), Azure Linux VM |

---

## Local Development Setup

### Prerequisites
- Python 3.11+
- Node.js 22+ and `npm`
- Docker Engine / Docker Desktop (Linux container mode) for real C++17 sandbox execution

### 1. Configure Environment
Copy the sanitized templates without committing secrets:
```bash
cp .env.example .env
cp ai-service/.env.example ai-service/.env
```

### 2. Start the AI Intelligence Service (Port `8001`)
```bash
cd ai-service
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8001
```
*(Runs cleanly in deterministic fallback mode when `AI_ENABLED=false` or no provider API key is set.)*

### 3. Build Sandbox & Start Validation Engine (Port `8002`, Linux / WSL Docker)
```bash
cd validation-engine
docker build -t codedna-sandbox:local .
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8002 --workers 1
```
*(To develop the UI/backend without Docker, set `USE_MOCK_VALIDATION=true` in `.env`; all simulated results are explicitly labeled.)*

### 4. Start the Application Backend (Port `8000`)
```bash
# From repository root
python -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

### 5. Start the Frontend (Port `5173`)
```bash
cd frontend
npm ci
npm run dev
```

---

## Testing & Benchmarking

All commands below are verified from a fresh repository checkout. Keep offline/simulated suites clearly distinct from real Docker C++17 execution suites:

```bash
# 1. Backend tests (from repo root; isolated SQLite + simulated service adapters)
pip install -r backend/requirements.txt
python -m pytest backend/tests/ -v

# 2. AI service offline unit, contract, security & evaluation-integrity tests (from ai-service/)
cd ai-service
pip install -r requirements.txt
python -m unittest discover -s tests -v

# 3. AI deterministic & leakage-ablation evaluation (from ai-service/; zero external LLM spend)
python evaluation/run_eval.py --mode leakage_ablation
# Opt-in external LLM evaluation (requires configured provider credentials & incurs API spend):
# python evaluation/run_eval.py --mode llm_only

# 4. Validation engine — Offline / Simulated tests (from validation-engine/)
cd validation-engine
pip install -r requirements-dev.txt
CODEDNA_PRODUCT_ROOT=.. CODEDNA_SHARED_FIXTURES=../fixtures/problems.json python -m pytest tests/ -v

# 5. Validation engine — Full Real Linux Docker C++17 Sandbox Suite (Linux / WSL Docker)
cd validation-engine
docker build -t codedna-sandbox:local .
export CODEDNA_SANDBOX_IMAGE=$(docker image inspect --format '{{.Id}}' codedna-sandbox:local)
CODEDNA_DOCKER_TESTS=1 CODEDNA_PRODUCT_ROOT=.. CODEDNA_SHARED_FIXTURES=../fixtures/problems.json \
  python -m pytest tests/ -v

# 6. Frontend typecheck & production build (from frontend/)
cd frontend
npm ci && npx tsc --noEmit && npm run build
```

For the reproducible four-arm adversarial strategy benchmark protocol and Docker release verification runbook, see:
- [`validation-engine/BENCHMARK_PROTOCOL.md`](validation-engine/BENCHMARK_PROTOCOL.md)
- [`validation-engine/RELEASE_GATE.md`](validation-engine/RELEASE_GATE.md)

---

## Deployment

Production containers are built and verified in GitHub Actions (`.github/workflows/ci.yml`), published to GHCR with immutable `sha-*` tags, and rolled out via manual approval in `.github/workflows/deploy-azure.yml`. See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) and [`docs/CI_CD.md`](docs/CI_CD.md).

---

## Documentation Index

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — System topology, service boundaries, and workflow lifecycle
- [`docs/API_CONTRACTS.md`](docs/API_CONTRACTS.md) — Versioned HTTP contracts, strategy registry, and benchmark catalog
- [`docs/SECURITY_ARCHITECTURE.md`](docs/SECURITY_ARCHITECTURE.md) — Authentication, session cookies, CSRF, rate limiting, and sandbox controls
- [`docs/PRODUCTION_FOUNDATION.md`](docs/PRODUCTION_FOUNDATION.md) — Phase 1 stabilization audit and async queue evaluation
- [`docs/DATABASE_MIGRATION_PLAN.md`](docs/DATABASE_MIGRATION_PLAN.md) — SQLite WAL hardening and PostgreSQL migration strategy
- [`docs/CI_CD.md`](docs/CI_CD.md) — GitHub Actions CI, GHCR publishing, and manual Azure CD
- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) — Production container topology, configuration, and rollback
- [`docs/KNOWN_LIMITATIONS.md`](docs/KNOWN_LIMITATIONS.md) — Current technical boundaries and deferred work
- [`ai-service/README.md`](ai-service/README.md) — AI Intelligence Service reference
- [`validation-engine/README.md`](validation-engine/README.md) — Validation Engine & C++17 sandbox reference
- [`validation-engine/STRATEGIES.md`](validation-engine/STRATEGIES.md) — Supported deterministic adversarial generator catalog

---

## Original Contributors

CodeDNA was originally created for the Holocron Hackathon (*Problem Statement IV: Adversarial Test Design and Offline Solution Validation Framework*) by:
- **Soumik** — AI Intelligence Service, system architecture, integration, and cloud deployment
- **Raunak** — Adversarial Validation Engine, deterministic generators, and Docker C++17 sandbox
- **Sagnik** — Product frontend, application backend, orchestration, and database layer
