# CodeDNA — CI/CD & Container Registry Architecture

**Engineering Principle:** *Build once. Test the image. Deploy the exact verified image.*

## 1. Continuous Integration ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml))
Triggers on pull requests to `main` and pushes to `main` (avoiding duplicate overlapping runs on feature branches), with `concurrency` cancellation, per-job timeouts, pip/npm caching, and Docker BuildKit GHA caching:
1. **`frontend`:** Node 22, `npm ci`, `npx tsc --noEmit`, `npm run build`.
2. **`backend`:** Python 3.12, `pip install -r backend/requirements.txt`, `pytest backend/tests/ -v` (auth, isolation, CSRF, rate limit, concurrency, and validation-integrity tests).
3. **`ai-service`:** Python 3.12, `unittest` suite (30 offline/contract/security tests) + `evaluation/run_eval.py`.
4. **`validation-sandbox`:** Ubuntu Linux runner with Docker; builds `codedna-sandbox:local`, resolves its immutable image ID (`CODEDNA_SANDBOX_IMAGE`), sets `CODEDNA_DOCKER_TESTS=1` and `CODEDNA_PRODUCT_ROOT=${{ github.workspace }}`, and runs all validation-engine tests including real C++17 compilation, differential execution, minimization, resource limits, and cross-service contract checks. **Fails CI if any non-xfail test is skipped.**
5. **`playwright-e2e`:** Isolated temporary SQLite database with deterministic mock backend (`USE_MOCK_AI=true`, `USE_MOCK_VALIDATION=true`, `COOKIE_SECURE=false`) + Vite preview build; verifies registration, login, logout, anonymous & cross-account isolation, Programmer & Problem Setter workspaces, incomplete verdict rendering, and mid-run problem-switch guards in headless Chromium.
6. **`container-images`:** Runs only after all 5 test jobs pass. Builds `frontend`, `backend`, `ai-service`, and `sandbox` with BuildKit GHA cache. On PRs, runs a **real multi-container Compose smoke test** (`docker-compose.prod.yml` verifying Nginx → Backend → AI Service). On `main` pushes, publishes immutable `sha-<12-hex>` tags to GHCR (`ghcr.io/<owner>/codedna-<service>:sha-<sha>`) and records resolved digests in `release-digests.txt` (5-day retention).

## 2. Controlled Production Deployment ([`.github/workflows/deploy-azure.yml`](../.github/workflows/deploy-azure.yml))
- Triggered **exclusively via manual `workflow_dispatch`** and scoped to `environment: production`.
- **Manual GitHub Configuration Required:** Declaring `environment: production` in YAML does **not** automatically enable reviewer approvals. You must configure **Required reviewers** in GitHub (`Settings -> Environments -> production`) and set:
  - **Environment Secrets:** `AZURE_CREDENTIALS`, `GHCR_READ_TOKEN`
  - **Environment Variables:** `AZURE_RESOURCE_GROUP`, `AZURE_VM_NAME`
- **CI Provenance Gate:** Verifies via GitHub API that the requested `sha-<12>` commit passed `.github/workflows/ci.yml` on `main` before contacting Azure.
- **Versioned Worker + Immutable Digests:** Pulls all 4 GHCR images, resolves immutable `@sha256:...` digests for `docker-compose.prod.yml` (`--no-build --pull never`), extracts the matching `validation-engine` source into `/opt/codedna/releases/<tag>/`, pins `CODEDNA_SANDBOX_IMAGE` in `/opt/codedna/worker.env`, and atomically swaps `/opt/codedna/current-worker`.
- **Bounded Health Polling & Full Rollback:** Polls frontend, backend, SQLite catalog, AI service, and `validation_engine.sandbox_ready == true` for up to 60s. On failure, pulls `rollback_tag` if needed and rolls back **both** Compose containers and the host validation worker/sandbox. Inspects `az vm run-command show --expand instanceView` so remote failures always fail the GitHub Actions job.
- **Separate Worker VM Topology:** On a two-VM setup, run the worker release block on the private Worker VM over private VNet and set `VALIDATION_ENGINE_URL` on the App VM to the Worker VM's private IP (never exposing TCP `8002` or `/var/run/docker.sock` to application containers).
