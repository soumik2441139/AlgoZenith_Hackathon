# CodeDNA — AI Intelligence Service (`ai-service/`)

Standalone FastAPI intelligence service for **CodeDNA** (*"Don't let AI solve your problem. Let it challenge your solution."*).

> **Philosophy:** AI hypothesizes. Our engine verifies. The programmer learns.

## Quick Start (Windows PowerShell)

```powershell
cd ai-service
pip install -r requirements.txt
Copy-Item .env.example .env
```

### 1. Run in Deterministic Fallback Mode (Offline — no API key needed)
```powershell
$env:AI_ENABLED="false"; $env:USE_MOCK_AI="false"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

### 2. Run in Simulated Mock Mode (Development/UI integration)
```powershell
$env:AI_ENABLED="true"; $env:USE_MOCK_AI="true"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

### 3. Run with a Live AI Provider (OpenAI, Groq, Gemini OpenAI-compat, or Ollama)
```powershell
$env:AI_ENABLED="true"; $env:USE_MOCK_AI="false"
$env:AI_PROVIDER="openai"; $env:AI_MODEL="gpt-4o-mini"; $env:AI_API_KEY="<your-key>"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

OpenAPI interactive docs: `http://127.0.0.1:8001/docs`

## Endpoints

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` | `/health` | Service liveness & explicit provider mode (`mock`, `fallback`, `live_configured`, `live_unconfigured`) |
| `GET` | `/capabilities` | Supported languages, mistake categories, approved strategy registry, and limitations |
| `POST` | `/v1/analyze` | Problem understanding, C++17 reasoning, assumption detection, wrong approaches, ranked strategies |
| `POST` | `/v1/model-wrong-approaches` | Problem Setter Mode: distinct likely wrong approaches + targeted strategies |
| `POST` | `/v1/explain` | Evidence-grounded explanations, counterexample interpretation, and 3-level progressive hints |
| `POST` | `/v1/hints` | Progressive hint retrieval (all levels or up to `current_hint_level`) |
| `POST` | `/v1/prioritize-strategies` | Constraint validation and mistake-aware deterministic strategy prioritization |

## Automated Tests, Benchmarks & Demos

```powershell
# Offline unit, integration, security, and regression tests (no paid API calls)
cd ai-service
python -m unittest discover -s tests -v

# Reproducible AI quality evaluation harness (Metrics A–G)
python evaluation/run_eval.py

# Standalone Demonstrations A–E
python demos/run_demos.py

# Opt-in live provider smoke test (requires credentials)
$env:RUN_LIVE_PROVIDER_TESTS="1"
python -m unittest tests/test_live_provider.py -v
```
