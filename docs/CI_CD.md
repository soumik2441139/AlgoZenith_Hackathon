# CodeDNA — CI/CD & Container Registry Architecture

**Engineering Principle:** *Build once. Test the image. Deploy the exact verified image.*

## 1. Continuous Integration ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml))
Runs automatically on pull requests to `main` and pushes to `main` / `refactor/*`:
1. **`frontend`:** Node 22, `npm ci`, `npx tsc --noEmit`, `npm run build`.
2. **`backend`:** Python 3.12, `pip install -r backend/requirements.txt`, `pytest backend/tests/ -v` (includes auth, isolation, CSRF, rate limit, concurrency, and validation-integrity tests).
3. **`ai-service`:** Python 3.12, `unittest` suite (30 offline/contract/security tests) + `evaluation/run_eval.py`.
4. **`validation-sandbox`:** Ubuntu Linux runner with Docker; builds `codedna-sandbox:local` and runs real Docker C++17 sandbox tests (`pytest validation-engine/tests/ -v`). **Fails CI if any non-xfail Docker test is silently skipped.**
5. **`container-images`:** Runs only after all 4 test jobs pass. Uses Docker BuildKit to build `frontend`, `backend`, `ai-service`, and `sandbox`. On `main` pushes, publishes immutable `sha-<12-hex>` tags to GitHub Container Registry (`ghcr.io/<owner>/codedna-<service>:sha-<sha>`) with minimal `packages: write` permissions.

## 2. Controlled Production Deployment ([`.github/workflows/deploy-azure.yml`](../.github/workflows/deploy-azure.yml))
- Triggered **exclusively via manual `workflow_dispatch`** and gated by GitHub Environment `production` approval.
- Accepts immutable `image_tag` (`sha-...`) and optional `rollback_tag`.
- Pulls pre-verified GHCR images on the Azure VM (`--no-build`), preserves the SQLite Docker volume, restarts `codedna-validation.service`, verifies `sandbox_ready: true`, and rolls back automatically if the health check fails.
- Enforces `concurrency: production-azure-deploy` to prevent overlapping rollouts.
