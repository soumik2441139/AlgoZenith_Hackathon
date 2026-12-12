# CodeDNA — Production Deployment Handoff (for Soumik / Azure)

**Branch:** `sagnik` (`main` untouched)  
**Scope:** Product & Integration (`frontend/`, `backend/`, `database/`, shared `contracts/`, `fixtures/`, container configs).

## 1. Production Files Added
- [backend/Dockerfile](file:///c:/AlgoZenith_Hackathon/backend/Dockerfile) — Python 3.11-slim, non-root user `codedna`, persistent `/data` mount for SQLite, healthcheck on `/api/v1/health`, defaults `USE_MOCK_AI=false` and `USE_MOCK_VALIDATION=false`.
- [frontend/Dockerfile](file:///c:/AlgoZenith_Hackathon/frontend/Dockerfile) — Multi-stage Node 22 build → Nginx 1.27 Alpine serving static SPA (`VITE_API_BASE_URL=/api/v1`).
- [frontend/nginx.conf](file:///c:/AlgoZenith_Hackathon/frontend/nginx.conf) — SPA fallback (`try_files`), `/api/` reverse proxy to `http://backend:8000/api/`, security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`), and `/healthz`.
- [docker-compose.prod.yml](file:///c:/AlgoZenith_Hackathon/docker-compose.prod.yml) — Wires `frontend`, `backend`, `codedna_sqlite_data` persistent volume, and commented blocks ready for `ai-service` (`8001`) and `validation-engine` (`8002`).
- [.env.prod.example](file:///c:/AlgoZenith_Hackathon/.env.prod.example) — Zero-secret production env template.

## 2. Unified Production Startup & Shutdown
```bash
# 1. Prepare env file (fill real origins/URLs, no mock mode)
cp .env.prod.example .env.prod

# 2. Build and start
docker compose --env-file .env.prod -f docker-compose.prod.yml up --build -d

# 3. Verify health
curl http://localhost:8000/api/v1/health
curl http://localhost:8080/healthz
curl http://localhost:8000/api/v1/services/status

# 4. Shutdown (preserves codedna_sqlite_data volume)
docker compose -f docker-compose.prod.yml down
```

## 3. Fail-Closed Guarantees in Production
- `USE_MOCK_AI=false` and `USE_MOCK_VALIDATION=false` are the Dockerfile and Compose defaults.
- If `validation-engine` (`8002`) is unreachable, `backend` returns `infrastructure_failure` and **never fabricates execution verdicts**.
- If `ai-service` (`8001`) is unreachable, `backend` gracefully continues deterministic validation with fallback strategies.
- Keep `validation-engine` **internal-only** in Azure Container Apps / Docker network (never publicly expose untrusted execution).

## 4. Regression Testing After Real Integration
Keep `frontend/e2e/codedna.spec.ts` and `backend/tests/` for post-merge regression verification:
```bash
python -m pytest backend/tests/ -v
cd frontend && npx playwright test
```
