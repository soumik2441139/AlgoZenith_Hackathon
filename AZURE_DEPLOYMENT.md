# CodeDNA — Unified Microsoft Azure Deployment Guide

> **Note:** No Azure resources have been provisioned automatically. Soumik will authorize and run infrastructure provisioning.

## 1. Recommended 2-VM Production Architecture

```text
Internet (HTTPS 443, restricted via TLS reverse proxy + Basic Auth / IP allowlist)
   │
   ▼
[Azure Linux App VM — Subnet 10.0.1.0/24]
  ├── frontend (Nginx, port 8080 behind TLS proxy)
  ├── backend  (FastAPI + SQLite volume, internal port 8000 only)
  └── ai-service (FastAPI, internal port 8001 only; NO Docker socket)
         │
         │  Private VNet only (NSG allows TCP 8002 ONLY from App VM private IP)
         ▼
[Private Azure Linux Worker VM — Subnet 10.0.2.0/24, NO Public IP]
  ├── validation-engine (host-side Python venv service on <worker-private-ip>:8002)
  └── Local Docker Engine running ephemeral non-root `codedna-sandbox:local` containers
      (--network=none, --read-only, --cap-drop=ALL, --security-opt=no-new-privileges,
       --pids-limit=32, --memory=128m/512m, bounded wall time)
```

**Why two VMs?** `validation-engine/Dockerfile` builds the isolated C++17 sandbox image (`codedna-sandbox:local`), not an API container. Keeping the Docker daemon and untrusted C++17 compilation/execution on a separate private Linux worker VM guarantees that `frontend`, `backend`, and `ai-service` never mount `/var/run/docker.sock`.

## 2. Virtual Network & Network Security Group (NSG) Rules
- **VNet:** `10.0.0.0/16` with `app-subnet` (`10.0.1.0/24`) and `worker-subnet` (`10.0.2.0/24`).
- **App VM NSG:**
  - Allow inbound `443` (HTTPS) from authorized demo/judge IPs (or behind TLS proxy with Basic Auth).
  - Allow inbound `22` (SSH) from Soumik's admin IP only (or Azure Bastion).
  - Deny inbound `8000`, `8001`, `8002` from the internet.
- **Worker VM NSG (no Public IP):**
  - Allow inbound `8002` **strictly** from App VM private IP (`10.0.1.4/32`).
  - Deny all other inbound traffic to `8002` and Docker daemon ports ahead of default VNet allow rules.

## 3. Security Notice — Restricted Single-User Demo Boundary
The hackathon backend currently uses `DEFAULT_PROFILE_ID` for mistake-memory workflows and does not implement multi-tenant user authentication. Before exposing the App VM over HTTPS:
1. Enforce **HTTP Basic Auth** (or IP allowlist / Cloudflare Access / Azure Front Door) at the TLS reverse proxy in front of Nginx.
2. Operate as a **restricted single-user hackathon demonstration** rather than open public code execution.
3. Monitor `GET /api/v1/services/status` to verify both transport liveness and `validation-engine` `sandbox_ready: true`.

## 4. Worker VM Setup (Ubuntu 24.04 LTS — `Standard_B2s` or `Standard_D2s_v5`)
```bash
# 1. Install Docker Engine, Python 3.12, venv, git
sudo apt-get update && sudo apt-get install -y docker.io python3-venv git curl
sudo usermod -aG docker codedna-worker  # dedicated service account

# 2. Clone repo and build the C++17 sandbox image
git clone https://github.com/soumik2441139/AlgoZenith_Hackathon.git /opt/codedna/repo
cd /opt/codedna/repo/validation-engine
docker build -t codedna-sandbox:local .

# 3. Create venv & run release gate verification (see validation-engine/RELEASE_GATE.md)
python3 -m venv /opt/codedna/venv
/opt/codedna/venv/bin/python -m pip install -r requirements.txt
export CODEDNA_SANDBOX_IMAGE=$(docker image inspect --format '{{.Id}}' codedna-sandbox:local)
export CODEDNA_PRODUCT_WALL_SECONDS=120

# 4. Run validation-engine bound to worker private IP (e.g., 10.0.2.10)
export CODEDNA_WORKER_HOST=10.0.2.10
/opt/codedna/venv/bin/python -m app serve --port 8002
```

## 5. Application VM Setup (Ubuntu 24.04 LTS — `Standard_B2s`)
```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2 git caddy
git clone https://github.com/soumik2441139/AlgoZenith_Hackathon.git /opt/codedna/repo
cd /opt/codedna/repo

# Prepare production env (fill AI_API_KEY and VALIDATION_ENGINE_URL=http://10.0.2.10:8002)
cp .env.prod.example .env.prod
chmod 600 .env.prod

# Build and start frontend + backend + ai-service (no mocks)
docker compose --env-file .env.prod -f docker-compose.prod.yml up --build -d

# Verify health from App VM
curl -fsS http://127.0.0.1:8080/healthz
curl -fsS http://127.0.0.1:8080/api/v1/services/status
```
Configure Caddy (or Nginx + Certbot) on port `443` with TLS and `basic_auth` proxying to `127.0.0.1:8080`.

## 6. Database Persistence, Backup & Rollback
- **Persistence:** SQLite lives in Docker named volume `codedna_sqlite_data` (`/data/codedna.db`).
- **Backup:** `docker run --rm -v codedna_sqlite_data:/data -v /opt/codedna/backups:/backup alpine cp /data/codedna.db /backup/codedna-$(date +%F-%H%M).db`
- **Restore:** Stop `backend`, copy backup over `/data/codedna.db`, restart `backend`.
- **Rollback:** `git checkout <previous-verified-tag>` and `docker compose --env-file .env.prod -f docker-compose.prod.yml up --build -d`.

## 7. Budget & Cost Considerations
- 2x `Standard_B2s` Linux VMs (2 vCPU, 4 GiB RAM each) + 30 GiB Standard SSDs: ~\$60–\$70/month (~$\$2$/day for hackathon duration). Stop/deallocate VMs immediately after judging to stop compute billing.
- AI provider cost is bounded by `AI_MAX_OUTPUT_TOKENS=1500`, `AI_MAX_RETRIES=2`, and local analysis caching; set `AI_ENABLED=false` for \$0 deterministic fallback operation.

## 8. Final Cloud Verification Checklist
- [ ] Worker VM `GET http://<worker-ip>:8002/health` reports `sandbox_ready: true`.
- [ ] Worker VM passes `validation-engine/RELEASE_GATE.md` (including Issue #1 binary-search `3 5 / 5 5 5` replay).
- [ ] App VM `GET /api/v1/services/status` shows both `ai` and `engine` as `ok` (`mode: real`, `is_simulated: false`).
- [ ] Programmer Mode discovers a real counterexample, minimizes it, displays hints, and persists the mistake across `backend` container restart.
- [ ] Problem Setter Mode executes real mutants and displays the detection matrix.
- [ ] Ports `8000`, `8001`, and `8002` are confirmed unreachable from the public internet.
