# CodeDNA AI Intelligence Service — Architecture & Integration Guide

## 1. Subsystem Boundaries

- **Owned by Soumik (`ai-service/`):** Problem understanding, static C++17 source reasoning, assumption detection, wrong-approach modeling, validated adversarial strategy recommendation & prioritization, evidence-grounded explanations, counterexample interpretation, 3-level progressive hints, and mistake-aware personalization.
- **No direct runtime coupling:** `ai-service` does NOT import `validation-engine`, does NOT access Docker, does NOT compile or execute C++17 code, and does NOT own the persistent mistake database.
- **Orchestration:** Sagnik's `backend/` invokes `ai-service` (port `8001`) and Raunak's `validation-engine` (port `8002`) independently.

## 2. Pipeline Stages (A–G)

1. **Stage A (Request Preparation):** Schema v1.x validation, size bounds, prompt-injection scanning.
2. **Stage B (Deterministic Baseline):** Formal JSON Schema constraint extraction (`problem_understanding.py`), static C++17 inspection (`source_reasoning.py`), constraint-aware assumption detection (`assumption_detector.py`), wrong-approach modeling (`wrong_approaches.py`), and mistake-history scoring (`personalization.py`).
3. **Stage C (Optional AI Provider):** Single bounded structured JSON call via `BaseAIProvider` (`OpenAICompatProvider` or `MockAIProvider`), bounded retries on transient errors only, 1 bounded JSON repair attempt.
4. **Stage D (Strict Output Verification):** Allowlist strategy validation, parameter safety validation, discarding unverified LLM line numbers.
5. **Stage E (Deterministic Strategy Ranking):** Transparent priority formula (0–100 selection preference, NOT bug probability), deduplication, and diversity quota.
6. **Stage F (Response & Bounded Cache):** Returns explicit `status` and `analysis_source` (`rule_based`, `mock`, `hybrid`).
7. **Stage G (Evidence Explanation & Hints):** Strictly separates observed facts from inferred root causes; guards hints so complete corrected code is never revealed.

## 3. Integration Guide for Raunak (`validation-engine/`)

- Approved strategy kinds are exposed live via `GET /capabilities` (`supported_strategies`) and defined in `app/strategies/registry.py`.
- `ai-service` guarantees:
  - Only allowlisted `kind` values are emitted.
  - All `parameters` are type-checked and screened against executable/URL/shell injection patterns.
  - Strategies violating formal `input_schema` constraints (e.g. `array.negative_only` when `minimum >= 0`, `array.duplicate_heavy` when `uniqueItems: true`, `array.unsorted` when `x-sorted: true`) are rejected before emission.
- When sending `ValidationReport` to `POST /v1/explain`, ensure `counterexamples[].candidate_execution_id` and `reference_execution_id` match entries in `executions[]`. Reference failures must produce `verdict: "inconclusive"`.

## 4. Integration Guide for Sagnik (`backend/`, `frontend/`, `database/`)

- Default base URL: `http://127.0.0.1:8001` (configure via `AI_SERVICE_URL`).
- Include `schema_version: "1.0"` and a unique `request_id` on every `POST /v1/*` request.
- Set `analysis_config.allow_external_ai = false` (or `AI_ENABLED=false`) for strict offline privacy mode — no source code leaves the host.
- Use `GET /health` to surface explicit UI badges (`fallback`, `mock`, `live_configured`, `live_unconfigured`).
- Render `explanations[].hints` progressively (levels 1 → 2 → 3) using frontend state; `ai-service` is stateless.

## 5. Security & Privacy Notes

- Prompt-injection defenses (data delimiters, pattern detection, strict allowlists, output schema validation) significantly reduce risk but do not guarantee complete immunity against novel adversarial phrasing.
- Secrets are read via `SecretStr`, never returned in `/health`, `/capabilities`, or error payloads, and redacted from error strings.
