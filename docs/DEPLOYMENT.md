# CodeDNA — Deployment & Rollback Guide

## 1. Production Architecture

CodeDNA separates public-facing web services from untrusted C++17 code execution:

- **Application Containers (`docker-compose.prod.yml`):**
  - `frontend` (Nginx 1.27 Alpine serving the React SPA and proxying `/api/` to `backend:8000`)
  - `backend` (FastAPI + SQLite WAL on persistent volume `codedna_sqlite_data`, non-root user `codedna`, internal port `8000`)
  - `ai-service` (FastAPI, non-root user `appuser`, internal port `8001`, deterministic fallback when LLM credentials are absent or unavailable)
- **Execution Worker (`validation-engine/`):**
  - Runs as a host-side Python `systemd` service (`codedna-validation.service`) on an Ubuntu Linux VM with a local Docker Engine.
  - Launches fresh, network-disabled, read-only, resource-bounded `codedna-sandbox:local` containers per compile/run.
  - **Security invariant:** `/var/run/docker.sock` is **never** mounted into `frontend`, `backend`, or `ai-service`.

For a recommended two-VM topology, run the application stack on an App VM and `validation-engine` on a separate private Worker VM reachable only over a private VNet (NSG allowing TCP `8002` solely from the App VM). For constrained single-VM deployments, layer `docker-compose.single-vm.yml` over `docker-compose.prod.yml` while keeping ports `8000`, `8001`, and `8002` blocked from public ingress.

## 2. Environment Configuration

Copy [`.env.prod.example`](../.env.prod.example) to `.env.prod` on the target host and populate secrets locally (never commit `.env.prod`):

- `USE_MOCK_AI=false`, `USE_MOCK_VALIDATION=false`
- `COOKIE_SECURE=true` (requires HTTPS termination via Caddy/Nginx)
- `CORS_ORIGINS=https://<your-domain>`
- `AI_PROVIDER=openai` (or `groq`), `AI_MODEL`, `AI_API_KEY` (or set `AI_ENABLED=false` for deterministic rule-based intelligence)
- `VALIDATION_ENGINE_URL=http://<private-worker-ip>:8002`

## 3. Controlled Release via GitHub Actions

CodeDNA follows **Build once → Test the image → Deploy the exact verified image** (see [`docs/CI_CD.md`](CI_CD.md)):

1. Merge an approved PR into `main`.
2. `.github/workflows/ci.yml` runs all test suites (including real Linux Docker C++17 sandbox verification) and publishes immutable images to GitHub Container Registry:
   - `ghcr.io/<owner>/codedna-frontend:sha-<12>`
   - `ghcr.io/<owner>/codedna-backend:sha-<12>`
   - `ghcr.io/<owner>/codedna-ai-service:sha-<12>`
3. Trigger **Deploy Azure (Controlled)** (`.github/workflows/deploy-azure.yml`) manually via `workflow_dispatch`:
   - `image_tag`: target immutable `sha-<12>` tag
   - `rollback_tag`: last known good `sha-<12>` tag
4. Approve the deployment in GitHub's `production` environment.
5. The workflow pulls the exact GHCR images on the VM (`--no-build`), preserves the SQLite volume, restarts `codedna-validation.service`, and verifies `/api/v1/health`.

## 4. Rollback Procedure

- **Automatic rollback:** If the post-deploy health check fails during `.github/workflows/deploy-azure.yml`, the script automatically restores `rollback_tag` and restarts the previous containers.
- **Manual rollback:** Re-run `.github/workflows/deploy-azure.yml` with `image_tag` set to the last known good `sha-<12>` tag.
- **Database backup:** Before any major schema upgrade, back up the `codedna_sqlite_data` volume using SQLite's online `.backup` command while the backend is running or stopped.

## 5. Sandbox Worker Verification

When provisioning or updating the Linux validation worker, follow the reproducible verification runbook in [`validation-engine/RELEASE_GATE.md`](../validation-engine/RELEASE_GATE.md) to confirm `sandbox_ready: true`, real C++17 differential execution, and Docker cgroup/seccomp enforcement.
