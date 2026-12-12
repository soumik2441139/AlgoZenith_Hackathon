# CodeDNA AI Intelligence Service — Microsoft Azure Deployment Guide

This guide prepares `ai-service/` for internal-only deployment on **Azure Container Apps** (recommended) or **Azure Container Instances** within a private virtual network. No Azure resources have been provisioned automatically.

## 1. Security & Network Topology
- **Ingress:** Configure `ai-service` with **internal-only ingress** (`--ingress internal`, target port `8001`). Never expose `ai-service` directly to the public internet.
- **Private Service-to-Service DNS:** Sagnik's `backend` container connects over the private container network via `AI_SERVICE_URL=http://ai-service:8001` (matching `docker-compose.prod.yml` and Azure Container Apps internal FQDN).
- **Non-Root Container:** The image runs as non-root user `appuser` with no shell/Docker access and zero hardcoded `localhost` bindings (`AI_SERVICE_HOST=0.0.0.0`).

## 2. Safe Credential Injection (Azure Key Vault / Container App Secrets)
Never bake `.env` files or API keys into the Docker image (`.dockerignore` blocks `.env*`). Inject secrets at runtime via Azure Container Apps secrets or Key Vault references:

| Environment Variable | Required in Prod | Recommended Value / Source |
| :--- | :--- | :--- |
| `AI_SERVICE_HOST` | Yes | `0.0.0.0` |
| `AI_SERVICE_PORT` | Yes | `8001` |
| `AI_ENABLED` | Yes | `true` (or `false` for strict offline deterministic fallback) |
| `USE_MOCK_AI` | Yes | `false` |
| `AI_PROVIDER` | Yes | `openai` \| `groq` \| `gemini_compat` |
| `AI_MODEL` | Yes | e.g. `gpt-4o-mini` / `gemini-2.0-flash` / `llama-3.3-70b-versatile` |
| `AI_API_KEY` | Secret | Injected from Azure Container App Secret / Key Vault (`secretref:ai-api-key`) |
| `AI_TIMEOUT_SECONDS` | Optional | `15.0` (keep below backend `SERVICE_TIMEOUT_SECONDS`) |
| `AI_MAX_RETRIES` | Optional | `1` or `2` |
| `AI_MAX_CONCURRENCY` | Optional | `8` |
| `AI_LOG_LEVEL` | Optional | `INFO` |

## 3. Build & Push Image to Azure Container Registry (ACR)
```powershell
cd ai-service
docker build -t codedna-ai-service:v1.0.0 .

# Tag and push to your ACR when ready
# docker tag codedna-ai-service:v1.0.0 <acr-name>.azurecr.io/codedna-ai-service:v1.0.0
# docker push <acr-name>.azurecr.io/codedna-ai-service:v1.0.0
```

## 4. Health Probes & Resilience
- **Liveness & Readiness Probe:** `GET /health` on port `8001` (returns `200 OK` without incurring paid AI API calls).
- **Graceful Degradation:** If the external LLM provider times out, rate-limits, or has missing credentials, `ai-service` automatically falls back to deterministic rule-based intelligence (`data_source="deterministic_fallback"`) instead of crashing.
