# CodeDNA — Product, Frontend & Integration Guide (`sagnik`)

This subsystem owns `frontend/`, `backend/`, and `database/`, plus proposed shared contracts (`contracts/codedna_contracts_v1.json`) and curated benchmark fixtures (`fixtures/problems.json`).

## Quick Start (Local Mock Mode — Zero External Services Required)

### 1. Backend (`localhost:8000`)
```powershell
python -m pip install -r backend/requirements.txt
python -m uvicorn backend.app.main:app --reload --port 8000
```
OpenAPI docs: `http://localhost:8000/docs`

### 2. Frontend (`localhost:5173`)
```powershell
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173`

## Switching Between Mock & Real Services
Copy `.env.example` to `.env` and adjust:
```env
AI_SERVICE_URL=http://localhost:8001
VALIDATION_ENGINE_URL=http://localhost:8002
USE_MOCK_AI=false
USE_MOCK_VALIDATION=false
```
- When `USE_MOCK_*=true`, results carry an explicit **Simulated Mock Data** badge.
- When `USE_MOCK_VALIDATION=false` and the engine is unreachable, the backend **fails closed** with `infrastructure_failure` and never fabricates execution results.
- When `USE_MOCK_AI=false` and AI is unreachable, deterministic validation still runs using fallback strategies and a deterministic evidence summary.

## Testing
```powershell
python -m pytest backend/tests/test_api.py -v
cd frontend
npm run build
```

## Integration Endpoints for Teammates
- **Soumik (`ai-service/`, port `8001`):**
  - `GET /health`
  - `POST /api/v1/analyze` → returns `AIAnalysis` (`contracts/codedna_contracts_v1.json`)
  - `POST /api/v1/explain` → returns `Explanation`
- **Raunak (`validation-engine/`, port `8002`):**
  - `GET /health`
  - `POST /api/v1/validate` → returns `ValidationReport`
  - `POST /api/v1/evaluate-suite` → returns `MutationReport`
