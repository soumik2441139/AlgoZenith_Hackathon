# CodeDNA — Team Integration Guide (`soumik` & `raunak`)

**Shared Contract Source of Truth:** `contracts/codedna_contracts_v1.json` (`schema_version = "1.0.0"`)  
**Benchmark Fixtures:** `fixtures/problems.json` (5 curated C++17 problems)  
**Backend Orchestrator:** `backend/app/main.py` (port `8000`)

---

## 1. Enum Values (`schema_version = "1.0.0"`)

| Enum | Allowed Values |
| :--- | :--- |
| `WorkflowStatus` | `created`, `queued`, `analyzing`, `validating`, `explaining`, `persisting`, `completed`, `partially_completed`, `failed`, `cancelled` |
| `Verdict` | `no_failure_found`, `verified_failure_found`, `compilation_error`, `runtime_error`, `time_limit_exceeded`, `inconclusive`, `infrastructure_failure`, `partially_completed` |
| `TestVerdict` | `pass`, `fail`, `compilation_error`, `runtime_error`, `time_limit_exceeded`, `inconclusive`, `not_executed` |
| `VerificationStatus` | `verified_execution`, `ai_hypothesis_unverified`, `inferred_from_evidence`, `simulated_mock` |
| `MistakeCategory` | `integer_overflow`, `incorrect_initialization`, `off_by_one_error`, `missing_edge_cases`, `invalid_sortedness_assumption`, `incorrect_greedy_assumption`, `duplicate_handling`, `binary_search_boundary_error`, `time_complexity_issue`, `incorrect_base_case`, `unclassified_failure` |
| `ClassificationStatus` | `confirmed`, `inferred`, `manually_corrected` |
| `CorrectionStatus` | `unresolved`, `resolved`, `reoccurred` |

## 2. Standard Error Structure (`StructuredError`)
All non-2xx service responses or infrastructure failures should follow:
```json
{
  "code": "VALIDATION_ENGINE_UNAVAILABLE",
  "message": "Human-readable diagnostic message",
  "service": "validation-engine",
  "retryable": true,
  "details": {},
  "timestamp": "2026-12-12T10:00:00+00:00"
}
```

---

## 3. AI Intelligence Service Contract — Soumik (`ai-service/`, `http://localhost:8001`)

### `GET /health`
Response (`200 OK`):
```json
{ "status": "ok", "provider": "gemini", "model": "..." }
```

### `POST /api/v1/analyze`
Request from `backend`:
```json
{
  "problem_id": "max-element-negative",
  "statement": "Given an array A of N integers...",
  "constraints": ["1 <= N <= 100000", "-10^9 <= A[i] <= 10^9"],
  "source_code": "#include <iostream>...",
  "mistake_history": [
    { "category": "incorrect_initialization", "problem_id": "max-element-negative", "recurrence_count": 2 }
  ]
}
```
Response (`200 OK` — must validate against `AIAnalysis`):
```json
{
  "schema_version": "1.0.0",
  "suspected_weaknesses": [
    {
      "category": "incorrect_initialization",
      "description": "Zero initialization fails when all inputs are negative.",
      "suggested_strategy_id": "all-negative-values",
      "verification_status": "ai_hypothesis_unverified"
    }
  ],
  "recommended_strategies": [
    {
      "strategy_id": "all-negative-values",
      "name": "All-Negative Domain",
      "description": "Generate strictly negative arrays.",
      "priority": 1,
      "target_category": "incorrect_initialization",
      "source": "ai"
    }
  ],
  "verification_status": "ai_hypothesis_unverified",
  "provider": "gemini",
  "model": "...",
  "summary": "Found 1 suspected weakness.",
  "data_source": "real",
  "is_simulated": false
}
```

### `POST /api/v1/explain`
Request from `backend`:
```json
{
  "problem_id": "max-element-negative",
  "statement": "...",
  "source_code": "...",
  "validation_report": { "...": "ValidationReport v1.0.0" }
}
```
Response (`200 OK` — must validate against `Explanation`):
```json
{
  "schema_version": "1.0.0",
  "what_failed": "Observed fail on strategy 'all-negative-values'.",
  "expected_behavior": "Expected output: '-1'",
  "observed_behavior": "Actual output: '0'",
  "investigation_guidance": "Check your initial maximum value against negative inputs.",
  "progressive_hints": [
    { "level": 1, "title": "Conceptual Check", "content": "..." },
    { "level": 2, "title": "Target Assumption", "content": "..." },
    { "level": 3, "title": "Reasoning Guidance", "content": "..." }
  ],
  "exposing_input": "1\n-1",
  "inferred_assumption": "Assumed at least one non-negative value.",
  "suggested_category": "incorrect_initialization",
  "verification_status": "inferred_from_evidence",
  "data_source": "real",
  "is_simulated": false
}
```

---

## 4. Adversarial Validation Engine Contract — Raunak (`validation-engine/`, `http://localhost:8002`)

### `GET /health`
Response (`200 OK`):
```json
{ "status": "ok", "sandbox": "docker-cpp17" }
```

### `POST /api/v1/validate`
Request from `backend`:
```json
{
  "problem_id": "max-element-negative",
  "formal_schema": { "type": "int_array", "n_min": 1, "n_max": 100000, "val_min": -1000000000, "val_max": 1000000000 },
  "constraints": ["1 <= N <= 100000"],
  "reference_solution": "#include <iostream>...",
  "candidate_solution": "#include <iostream>...",
  "strategies": [{ "strategy_id": "all-negative-values", "name": "All-Negative Domain", "description": "...", "priority": 1 }],
  "test_count": 30,
  "seed": 42,
  "minimization_enabled": true
}
```
Response (`200 OK` — must validate against `ValidationReport`):
```json
{
  "schema_version": "1.0.0",
  "verdict": "verified_failure_found",
  "tests_executed": 30,
  "tests_passed": 29,
  "tests_failed": 1,
  "tests_inconclusive": 0,
  "results": [
    {
      "test_id": "adv_1",
      "input_data": "5\n-142 -58 -91 -12 -305",
      "verdict": "fail",
      "strategy_id": "all-negative-values",
      "execution_status": "executed",
      "expected_output": "-12",
      "actual_output": "0",
      "runtime_ms": 1.8,
      "memory_kb": 3328,
      "counterexample": {
        "original_input": "5\n-142 -58 -91 -12 -305",
        "reduced_input": "1\n-1",
        "reduction_succeeded": true,
        "original_complexity": 22,
        "reduced_complexity": 4,
        "reduction_attempts": 7,
        "budget_exhausted": false,
        "complexity_metric_name": "character_length"
      }
    }
  ],
  "duration_ms": 84.2,
  "strategies_used": ["all-negative-values"],
  "seed": 42,
  "runtime_info": "g++ -std=c++17 (isolated)",
  "data_source": "real",
  "is_simulated": false
}
```

### `POST /api/v1/evaluate-suite`
Request from `backend`:
```json
{
  "problem_id": "array-sum-overflow",
  "formal_schema": { "type": "int_array" },
  "constraints": ["..."],
  "reference_solution": "#include <iostream>...",
  "mutants": [
    { "mutant_id": "m_int32_sum", "name": "32-bit Accumulator", "source_code": "...", "category": "integer_overflow" }
  ],
  "strategies": [{ "strategy_id": "overflow-stress", "name": "64-bit Overflow Stress", "description": "...", "priority": 1 }],
  "test_count": 25,
  "seed": 42
}
```
Response (`200 OK` — must validate against `MutationReport`):
```json
{
  "schema_version": "1.0.0",
  "total_mutants": 2,
  "executable_mutants": 1,
  "compilation_invalid_mutants": 1,
  "detected_mutants": 1,
  "surviving_mutants": 0,
  "mutation_detection_rate": 100.0,
  "tests_generated": 25,
  "tests_executed": 5,
  "mutants": [
    {
      "mutant_id": "m_int32_sum",
      "name": "32-bit Accumulator",
      "category": "integer_overflow",
      "compile_status": "compiled",
      "detected": true,
      "detected_by_test_ids": ["adv_1"],
      "status": "detected"
    }
  ],
  "matrix": [
    { "test_id": "adv_1", "strategy_id": "overflow-stress", "input_preview": "3 | 1000000000 1000000000 200000000", "cells": { "m_int32_sum": "detected" } }
  ],
  "data_source": "real",
  "is_simulated": false
}
```

---

## 5. Service Mode Matrix & Switching to Real Services

| Mode Combination | `USE_MOCK_AI` | `USE_MOCK_VALIDATION` | Result Behavior |
| :--- | :--- | :--- | :--- |
| Mock + Mock (default) | `true` | `true` | Fully standalone local demo; all results labeled `Simulated Mock Data`. |
| Real AI + Mock Validation | `false` | `true` | Live AI analysis/hints (`8001`); simulated execution labeled `Simulated Mock Data`. Simulated mistakes are excluded from real AI personalization. |
| Mock AI + Real Validation | `true` | `false` | Simulated AI hypotheses; real isolated C++17 execution (`8002`). |
| Real AI + Real Validation | `false` | `false` | Full live CodeDNA pipeline; fails closed with `infrastructure_failure` if `8002` is unreachable, falls back deterministically if `8001` is unreachable. |

### 3-Service Startup Procedure
1. Start **AI Service** (`localhost:8001`) and verify `GET http://localhost:8001/health`.
2. Start **Validation Engine** (`localhost:8002`) and verify `GET http://localhost:8002/health`.
3. Create `.env` from `.env.example` and set:
   ```env
   AI_SERVICE_URL=http://localhost:8001
   VALIDATION_ENGINE_URL=http://localhost:8002
   USE_MOCK_AI=false
   USE_MOCK_VALIDATION=false
   ```
4. Start **Main Backend** (`localhost:8000`):
   ```powershell
   python -m uvicorn backend.app.main:app --reload --port 8000
   ```
5. Start **Frontend** (`localhost:5173`):
   ```powershell
   cd frontend
   npm run dev
   ```
6. Open `http://localhost:5173/settings` and verify both **AI** and **Engine** show `LIVE`.
