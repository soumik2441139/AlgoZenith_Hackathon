#!/usr/bin/env bash
# Reproducible Azure Validation Worker VM Bootstrap (H9)
#
# Installs the pinned CodeDNA validation-engine release, pulls the digest-pinned
# sandbox container image, creates an isolated Python venv, and installs/enables
# two hardened systemd units:
#   - codedna-validation.service (127.0.0.1:8002, never exposed publicly)
#   - codedna-worker-agent.service (outbound-only HTTPS pull worker)
#
# Required environment variables (sourced from /opt/codedna/worker.env):
#   CODEDNA_BACKEND_URL
#   WORKER_SHARED_SECRET
#   CODEDNA_SANDBOX_IMAGE         (digest-pinned ghcr.io/.../codedna-sandbox@sha256:...)
#   CODEDNA_REPO_URL              (default: https://github.com/soumik2441139/AlgoZenith_Hackathon.git)
#   CODEDNA_RELEASE_SHA           (pinned 40-char Git commit SHA)
set -euo pipefail

ENV_FILE="${CODEDNA_WORKER_ENV_FILE:-/opt/codedna/worker.env}"
INSTALL_DIR="${CODEDNA_INSTALL_DIR:-/opt/codedna}"
REPO_DIR="${INSTALL_DIR}/repo"
VENV_DIR="${INSTALL_DIR}/.venv"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "ERROR: ${ENV_FILE} not found." >&2
  exit 1
fi

set -a
# shellcheck source=/dev/null
source "${ENV_FILE}"
set +a

: "${CODEDNA_BACKEND_URL:?CODEDNA_BACKEND_URL is required}"
: "${WORKER_SHARED_SECRET:?WORKER_SHARED_SECRET is required}"
: "${CODEDNA_SANDBOX_IMAGE:?CODEDNA_SANDBOX_IMAGE is required}"
CODEDNA_REPO_URL="${CODEDNA_REPO_URL:-https://github.com/soumik2441139/AlgoZenith_Hackathon.git}"
: "${CODEDNA_RELEASE_SHA:?CODEDNA_RELEASE_SHA (pinned commit SHA) is required}"

mkdir -p "${INSTALL_DIR}"
chmod 0600 "${ENV_FILE}"

# 1. Fetch exact pinned commit (never track floating branches on production worker)
if [[ ! -d "${REPO_DIR}/.git" ]]; then
  git clone --no-checkout "${CODEDNA_REPO_URL}" "${REPO_DIR}"
fi
git -C "${REPO_DIR}" fetch --depth 1 origin "${CODEDNA_RELEASE_SHA}"
git -C "${REPO_DIR}" checkout --force "${CODEDNA_RELEASE_SHA}"

# 2. Create isolated Python venv with pinned validation-engine + worker_agent deps
python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --no-cache-dir --upgrade pip
"${VENV_DIR}/bin/pip" install --no-cache-dir -r "${REPO_DIR}/validation-engine/requirements.txt" httpx

# 3. Pull exact digest-pinned sandbox image (fail closed if missing/unreachable)
systemctl enable --now docker
docker pull "${CODEDNA_SANDBOX_IMAGE}"
docker image inspect "${CODEDNA_SANDBOX_IMAGE}" >/dev/null

# 4. Install systemd unit for loopback-only validation-engine (127.0.0.1:8002)
cat >/etc/systemd/system/codedna-validation.service <<EOF
[Unit]
Description=CodeDNA Isolated Validation Engine (Loopback Only)
After=network-online.target docker.service
Requires=docker.service

[Service]
Type=simple
WorkingDirectory=${REPO_DIR}/validation-engine
EnvironmentFile=${ENV_FILE}
ExecStart=${VENV_DIR}/bin/uvicorn app.main:app --host 127.0.0.1 --port 8002
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

# 5. Install systemd unit for outbound-only pull worker agent
cat >/etc/systemd/system/codedna-worker-agent.service <<EOF
[Unit]
Description=CodeDNA Outbound Pull Worker Agent
After=network-online.target docker.service codedna-validation.service
Requires=codedna-validation.service

[Service]
Type=simple
WorkingDirectory=${REPO_DIR}
EnvironmentFile=${ENV_FILE}
ExecStart=${VENV_DIR}/bin/python ${REPO_DIR}/scripts/worker_agent.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now codedna-validation.service
systemctl enable --now codedna-worker-agent.service

# 6. Verify local validation-engine reports sandbox_ready=true
for _ in $(seq 1 15); do
  if curl -fsS http://127.0.0.1:8002/health | grep -q '"sandbox_ready":true'; then
    echo "CodeDNA Azure worker bootstrap succeeded (sandbox_ready=true)."
    exit 0
  fi
  sleep 2
done

echo "ERROR: validation-engine failed to reach sandbox_ready=true." >&2
exit 1
