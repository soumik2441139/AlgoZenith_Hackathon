# CodeDNA — Adversarial Coding Intelligence

> **Don't let AI solve your problem. Let it challenge your solution.**  
> **Philosophy:** AI hypothesizes. Our engine verifies. The programmer learns.

Official Problem Statement IV (Holocron Hackathon): **Adversarial Test Design and Offline Solution Validation Framework**.

---

## Problem & Core Features
Traditional AI coding assistants rush to patch code, bypassing independent debugging. **CodeDNA** acts as an adversarial reviewer backed by deterministic verification:
1. **Algorithmic Assumption & Wrong-Approach Modeling (`ai-service/`):** Analyzes formal constraints and C++17 code to hypothesize hidden assumptions and rank targeted adversarial strategies.
2. **Constraint-Valid Generation & Isolated Execution (`validation-engine/`):** Generates valid inputs (sampling up to 2,048 array elements), compiles and runs C++17 candidate vs. trusted reference in network-disabled Docker sandboxes, minimizes counterexamples, and runs mutation suites.
3. **Evidence-Grounded Explanations & Progressive Hints (`ai-service/` + `frontend/`):** Separates verified execution facts from inferred root causes and reveals 3-level reasoning hints without leaking complete corrected code.
4. **Mistake-Aware Personalization (`backend/` + `database/` + `ai-service/`):** Remembers verified mistake patterns in SQLite and prioritizes relevant adversarial strategies on future submissions.
5. **Fail-Closed & Offline-Capable:** Validation never fabricates execution verdicts when the sandbox is unavailable, and the AI service falls back cleanly to deterministic rule-based intelligence when external AI is disabled or unreachable.

---

## Architecture & Team Responsibilities

| Subsystem | Directory | Port | Owner | Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **Product UI & Orchestrator** | `frontend/`, `backend/`, `database/`, `contracts/`, `fixtures/` | `5173` / `8000` | Sagnik (`sagnik`) | React/Vite UI, FastAPI orchestration, SQLite persistence, canonical v1.0.0 contracts |
| **AI Intelligence Service** | `ai-service/` | `8001` | Soumik (`soumik`) | Problem/code reasoning, assumption detection, strategy ranking, explanations, progressive hints, Azure deployment |
| **Adversarial Validation Engine** | `validation-engine/` | `8002` | Raunak (`raunak`) | Constraint validation, deterministic/adversarial generation, isolated Docker C++17 execution, shrinking, mutation testing |

---

## Quick Local Startup (Development)

### 1. AI Intelligence Service (`localhost:8001`)
```powershell
cd ai-service
pip install -r requirements.txt
$env:AI_ENABLED="false"; $env:USE_MOCK_AI="false"   # offline deterministic mode (or set AI_API_KEY for live LLM)
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

### 2. Adversarial Validation Engine (`localhost:8002`, requires Linux Docker Engine)
```powershell
cd validation-engine
pip install -r requirements.txt
docker build -t codedna-sandbox:local .
$env:CODEDNA_PRODUCT_WALL_SECONDS="120"
python -m app serve --host 127.0.0.1 --port 8002
```

### 3. Application Backend (`localhost:8000`) & Frontend (`localhost:5173`)
```powershell
# Terminal 3 — Backend (from repo root)
pip install -r backend/requirements.txt
$env:AI_SERVICE_URL="http://127.0.0.1:8001"
$env:VALIDATION_ENGINE_URL="http://127.0.0.1:8002"
$env:USE_MOCK_AI="false"; $env:USE_MOCK_VALIDATION="false"
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

# Terminal 4 — Frontend
cd frontend && npm install && npm run dev
```

---

## Testing Commands
```powershell
# AI Intelligence Service (offline unit, integration, compatibility, security)
cd ai-service && python -m unittest discover -s tests -v
cd ai-service && python evaluation/run_eval.py

# Validation Engine (see validation-engine/RELEASE_GATE.md for live Docker checks)
cd validation-engine && python -m unittest discover -s tests -v

# Backend & Frontend
python -m pytest backend/tests/ -v
cd frontend && npm run build
```

---

## Honest Verification & Known Limitations
- **Simulated vs. Verified Policy:** Mock responses are explicitly tagged `is_simulated: true` / `data_source: "mock"` and are excluded from real mistake personalization. Passing a finite test suite never claims mathematical correctness.
- **Validation Sampling Cap:** The validation engine currently samples up to **2,048 array elements** and **32 generated cases** per product request even when formal constraints allow `n <= 100,000`.
- **Pending Release Gates:** Live Docker C++17 sandbox execution (including GitHub Issue #1 `binary-search-boundary` replay on `3 5 / 5 5 5`) and opt-in live LLM provider verification (`RUN_LIVE_PROVIDER_TESTS=1`) require a running Linux Docker daemon and local `AI_API_KEY`.
- **Deployment:** See [AZURE_DEPLOYMENT.md](file:///e:/hackathon_12thDec/AZURE_DEPLOYMENT.md) for the 2-VM Microsoft Azure architecture (App VM + Private Execution Worker VM).
