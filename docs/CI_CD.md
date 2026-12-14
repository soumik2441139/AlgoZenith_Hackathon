# CodeDNA — CI/CD, Verification Boundaries & Production Runbook

**Engineering Principle:** *Build once. Smoke-test the exact image. Promote by immutable digest.*

## 1. Continuous Integration ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml))

Triggers on pull requests targeting `main` or `optimization/azure-budget-v2`, and pushes to `main`.

### Distinct Verification Scopes (Honest Coverage Boundaries)
1. **Real Linux Docker C++17 Sandbox Verification (`validation-sandbox`):**
   - Builds `codedna-sandbox:local`, resolves its immutable `sha256:` image ID, sets `CODEDNA_DOCKER_TESTS=1` and `CODEDNA_PRODUCT_ROOT=${{ github.workspace }}`, and executes the validation-engine suite (real `g++` C++17 compilation, differential execution, counterexample minimization, mutation testing, cgroup/seccomp/network isolation, and cross-service Pydantic contract validation). **Fails CI if any non-xfail test is skipped.**
   - After the suite and zero-mock full-stack integration pass, exports that image as `sandbox-image.tar` with `sandbox-image.id` into a run-scoped artifact. Promotion downloads and loads this archive, checks the image ID before retagging, and never rebuilds the sandbox.
2. **App-Container Compose Smoke Test (`container-images`):**
   - Builds the three app images and dedicated Modal consumer image once (`--load` with BuildKit GHA cache), verifies the consumer's pinned SDK/import contract without credentials, imports the exact tested sandbox, and boots `docker-compose.prod.yml` to verify Nginx/backend/AI connectivity. Main-only publication includes the consumer digest; existing VM deployment still consumes its original four image entries. The separate ACA consumer requires the approved staging overlay in `HYBRID_STAGING.md`.
   - *Scope note:* Does not attach a live host validation worker inside the Compose smoke container; real C++17 sandbox execution is verified independently in `validation-sandbox`.
3. **Browser E2E Verification (`playwright-e2e`):**
   - Runs headless Chromium against an isolated temporary SQLite database with deterministic mock AI/validation adapters (`USE_MOCK_AI=true`, `USE_MOCK_VALIDATION=true`, `COOKIE_SECURE=false`). Verifies auth lifecycle, cross-account & anonymous isolation, workspaces, mid-run switch locks, and incomplete verdict rendering.
4. **Promotion & 90-Day Release Manifest (`main` pushes only):**
   - After the Compose smoke test passes, pushes the **exact tested images** (`docker push`, zero rebuild) to GHCR, writes immutable `@sha256:...` digests into `release-digests.txt` + `$GITHUB_STEP_SUMMARY`, and retains the artifact for **90 days**.
5. **Database compatibility (`backend`):**
   - Runs migration regressions against temporary SQLite databases and a disposable PostgreSQL 16 service. `CODEDNA_TEST_POSTGRES_URL` enables per-test PostgreSQL schemas; production databases and credentials are never used.

## 2. Controlled Production Deployment ([`.github/workflows/deploy-azure.yml`](../.github/workflows/deploy-azure.yml))

- **CI Manifest Verification:** Resolves the exact passed `ci.yml` run on `main`, downloads `release-digests-<tag>`, validates all 4 `@sha256:...` digests, and pulls strictly by digest on the VM.
- **Pre-Deploy SQLite Backup:** Forwards the backup program through `docker exec -i` and takes an online SQLite `.backup()` to `/opt/codedna/backups/codedna-pre-<tag>-<ts>.db` before modifying containers.
- **Stage-Wide Recovery & First-Release Rollback:** Snapshots currently running local image IDs + worker path into `/opt/codedna/pre-deploy-snapshot.env` and installs a bash `ERR` trap so failures at **any** stage (pull, venv install, compose startup, or 60s health polling) roll back to either `rollback_tag` (verified GHCR manifest) or the pre-deploy local snapshot (for the first GHCR rollout).
- **Remote Exit Propagation:** Inspects `az vm run-command show --expand instanceView` (`executionState == "Succeeded"` and `exitCode == 0`).
- **Rollback failure propagation:** Every operation in deployment and local-snapshot recovery explicitly returns failure, including when Bash disables `errexit` inside conditionally invoked functions. Local shim tests inject each rollback image-pull failure and require critical exit code 2 rather than a recovery-success message. A missing previous worker cannot become a snapshot merely because `readlink -f` returns its absolute path: local recovery requires a captured existing worker directory and sandbox image. These tests do not establish live Azure CLI/systemd behavior or rehearse legacy-worker recovery on a staging VM.

## 3. Manual Production Configuration Checklist

### A. GitHub `production` Environment
1. Open **Repository Settings → Environments → New environment → `production`**.
2. Enable **Required reviewers** and add yourself (note: required reviewers on environments require a **public repository** or a **GitHub Pro/Team/Enterprise** plan on private repositories).
3. Add **Environment Secrets**:
   - `AZURE_CLIENT_ID` — Entra ID App Registration (federated OIDC) client ID
   - `AZURE_TENANT_ID` — Entra ID tenant ID
   - `AZURE_SUBSCRIPTION_ID` — Azure subscription ID
   - `GHCR_READ_TOKEN` — Fine-grained/classic PAT with `read:packages` scope
4. Add **Environment Variables**:
   - `AZURE_RESOURCE_GROUP` — `codedna-rg`
   - `AZURE_VM_NAME` — `codedna-vm`

### B. Least-Privilege Azure OIDC Setup (Preferred over Static Secrets)
```bash
# 1. Create Entra ID App + Service Principal
APP_ID=$(az ad app create --display-name "codedna-github-deploy" --query appId -o tsv)
az ad sp create --id "$APP_ID"

# 2. Add Federated Credential scoped strictly to GitHub Environment 'production'
az ad app federated-credential create --id "$APP_ID" --parameters '{
  "name": "github-prod-env",
  "issuer": "https://token.actions.githubusercontent.com",
  "subject": "repo:soumik2441139/AlgoZenith_Hackathon:environment:production",
  "audiences": ["api://AzureADTokenExchange"]
}'

# 3. Grant least-privilege Virtual Machine Contributor ONLY on codedna-rg
SUB_ID=$(az account show --query id -o tsv)
az role assignment create --assignee "$APP_ID" \
  --role "Virtual Machine Contributor" \
  --scope "/subscriptions/${SUB_ID}/resourceGroups/codedna-rg"
```

### C. Versioned Validation Worker `systemd` Unit (`/etc/systemd/system/codedna-validation.service`)
```ini
[Unit]
Description=CodeDNA Adversarial Validation Engine (Versioned Worker)
After=network.target docker.service
Requires=docker.service

[Service]
Type=simple
WorkingDirectory=/opt/codedna/current-worker/validation-engine
EnvironmentFile=/opt/codedna/worker.env
ExecStart=/opt/codedna/current-worker/venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8002 --workers 1 --limit-concurrency 16
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
```
*(Ensure Azure NSG blocks TCP `8002` from public internet; allow only Docker bridge / private App VM subnet.)*

### D. Initial Backup & First-Release Rollout
1. Run an initial manual backup on the VM before first CD rollout:
   `docker exec codedna-backend python -c "import sqlite3; s=sqlite3.connect('/data/codedna.db'); d=sqlite3.connect('/data/initial-backup.db'); s.backup(d); d.close(); s.close()"`
   and copy `/data/initial-backup.db` to `/opt/codedna/backups/`.
2. Merge approved PR to `main` → wait for `ci.yml` to publish `sha-<12>` and upload `release-digests-sha-<12>`.
3. Trigger **Deploy Verified Images to Azure** with `image_tag=sha-<12>` and `rollback_tag=""` (empty so any failure falls back to the pre-deploy local snapshot) → approve in GitHub `production` environment.
