#!/usr/bin/env bash
# CodeDNA Production Release & Automatic Rollback Script
# Executed remotely via `az vm run-command create --script @scripts/deploy_release.sh`
# or tested locally with failure-injection shims.
set -Eeuo pipefail

REPO_DIR="${REPO_DIR:-/opt/codedna/repo}"
RELEASES_DIR="${RELEASES_DIR:-/opt/codedna/releases}"
CURRENT_WORKER="${CURRENT_WORKER:-/opt/codedna/current-worker}"
WORKER_ENV="${WORKER_ENV:-/opt/codedna/worker.env}"
BACKUP_DIR="${BACKUP_DIR:-/opt/codedna/backups}"
SNAPSHOT_FILE="${SNAPSHOT_FILE:-/opt/codedna/pre-deploy-snapshot.env}"
HEALTH_BASE_URL="${HEALTH_BASE_URL:-http://127.0.0.1:8080}"
HEALTH_POLL_ATTEMPTS="${HEALTH_POLL_ATTEMPTS:-30}"
HEALTH_POLL_INTERVAL="${HEALTH_POLL_INTERVAL:-2}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

IMAGE_TAG="${IMAGE_TAG:?IMAGE_TAG is required}"
TARGET_SHA="${TARGET_SHA:?TARGET_SHA is required}"
TARGET_FE_REF="${TARGET_FE_REF:?TARGET_FE_REF is required}"
TARGET_BE_REF="${TARGET_BE_REF:?TARGET_BE_REF is required}"
TARGET_AI_REF="${TARGET_AI_REF:?TARGET_AI_REF is required}"
TARGET_SB_REF="${TARGET_SB_REF:?TARGET_SB_REF is required}"
GHCR_OWNER="${GHCR_OWNER:?GHCR_OWNER is required}"
GHCR_TOKEN="${GHCR_TOKEN:-}"

ROLLBACK_TAG="${ROLLBACK_TAG:-}"
RB_SHA="${RB_SHA:-}"
RB_FE_REF="${RB_FE_REF:-}"
RB_BE_REF="${RB_BE_REF:-}"
RB_AI_REF="${RB_AI_REF:-}"
RB_SB_REF="${RB_SB_REF:-}"

ROLLED_BACK="false"
PREV_FE=""
PREV_BE=""
PREV_AI=""
PREV_SB=""
PREV_WORKER=""
PREV_GIT_SHA=""

mkdir -p "$RELEASES_DIR" "$BACKUP_DIR"
cd "$REPO_DIR"

backup_sqlite() {
  echo "=== 1. Pre-deploy SQLite online backup ==="
  local TS
  TS=$(date -u +%Y%m%dT%H%M%SZ)
  if docker ps -q -f name=codedna-backend | grep -q .; then
    local CONTAINER_TMP="/data/pre-deploy-${IMAGE_TAG}-${TS}.db"
    docker exec -i codedna-backend python - "$CONTAINER_TMP" <<'PYEOF'
import sqlite3, sys
dst_path = sys.argv[1]
src = sqlite3.connect("/data/codedna.db")
dst = sqlite3.connect(dst_path)
src.backup(dst)
dst.close()
src.close()
PYEOF
    docker cp "codedna-backend:${CONTAINER_TMP}" "${BACKUP_DIR}/codedna-pre-${IMAGE_TAG}-${TS}.db"
    docker exec codedna-backend rm -f "${CONTAINER_TMP}"
    echo "Backed up SQLite DB to ${BACKUP_DIR}/codedna-pre-${IMAGE_TAG}-${TS}.db"
  else
    echo "No running codedna-backend container found; skipping online container backup."
  fi
}

snapshot_pre_deploy() {
  echo "=== 2. Snapshot pre-deploy running images & worker for first-release rollback ==="
  PREV_FE=$(docker inspect --format '{{.Image}}' codedna-frontend 2>/dev/null || true)
  PREV_BE=$(docker inspect --format '{{.Image}}' codedna-backend 2>/dev/null || true)
  PREV_AI=$(docker inspect --format '{{.Image}}' codedna-ai-service 2>/dev/null || true)
  PREV_SB=$(docker image inspect --format '{{.Id}}' codedna-sandbox:local 2>/dev/null || true)
  # `readlink -f` can succeed for a missing final path: that is no snapshot.
  if [ -e "$CURRENT_WORKER" ]; then
    PREV_WORKER=$(readlink -f "$CURRENT_WORKER" 2>/dev/null || true)
  fi
  PREV_GIT_SHA=$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || true)
  printf "%s\n" \
    "PREV_FE=${PREV_FE}" \
    "PREV_BE=${PREV_BE}" \
    "PREV_AI=${PREV_AI}" \
    "PREV_SB=${PREV_SB}" \
    "PREV_WORKER=${PREV_WORKER}" \
    "PREV_GIT_SHA=${PREV_GIT_SHA}" > "$SNAPSHOT_FILE"
}

check_status_json() {
  local payload="$1"
  "$PYTHON_BIN" - "$payload" <<'PYEOF'
import json, sys
s = json.loads(sys.argv[1])
ve = s.get("validation_engine", {})
ve_ready = ve.get("sandbox_ready") is True or ve.get("details", {}).get("sandbox_ready") is True
ok = (
    s.get("database", {}).get("status") == "ok"
    and s.get("ai_service", {}).get("status") in ("ok", "disabled")
    and ve_ready
)
sys.exit(0 if ok else 1)
PYEOF
}

verify_health() {
  echo "=== Polling readiness (max ${HEALTH_POLL_ATTEMPTS} attempts) ==="
  local i STATUS_JSON
  for i in $(seq 1 "$HEALTH_POLL_ATTEMPTS"); do
    if curl -fsS "${HEALTH_BASE_URL}/" >/dev/null 2>&1 \
       && STATUS_JSON=$(curl -fsS "${HEALTH_BASE_URL}/api/v1/services/status" 2>/dev/null) \
       && check_status_json "$STATUS_JSON" \
       && curl -fsS "${HEALTH_BASE_URL}/api/v1/problems" 2>/dev/null | grep -q "max-element-negative"; then
      echo "All services healthy (frontend, backend, SQLite, AI, validation sandbox_ready=true)."
      return 0
    fi
    sleep "$HEALTH_POLL_INTERVAL"
  done
  echo "ERROR: Readiness verification failed after ${HEALTH_POLL_ATTEMPTS} attempts." >&2
  return 1
}

deploy_manifest() {
  local TAG="$1" SHA="$2" FE="$3" BE="$4" AI="$5" SB="$6"
  local REL_DIR="${RELEASES_DIR}/${TAG}"

  echo "=== Pulling manifest-verified immutable digests for ${TAG} ==="
  # Explicit propagation is required when recovery calls this function from `if`.
  # Bash disables errexit throughout functions evaluated in conditional lists.
  docker pull "$FE" || return $?
  docker pull "$BE" || return $?
  docker pull "$AI" || return $?
  docker pull "$SB" || return $?

  local SB_ID
  SB_ID=$(docker image inspect --format '{{.Id}}' "$SB") || return $?

  echo "=== Deploying versioned validation-engine worker (${SHA}) ==="
  if [ ! -d "${REL_DIR}/validation-engine" ]; then
    mkdir -p "$REL_DIR" || return $?
    git -C "$REPO_DIR" archive "$SHA" validation-engine | tar -x -C "$REL_DIR" || return $?
    "$PYTHON_BIN" -m venv "${REL_DIR}/venv" || return $?
    "${REL_DIR}/venv/bin/pip" install --no-cache-dir -r "${REL_DIR}/validation-engine/requirements.txt" || return $?
  fi
  ln -sfn "$REL_DIR" "$CURRENT_WORKER" || return $?
  printf "%s\n" \
    "CODEDNA_SANDBOX_IMAGE=${SB_ID}" \
    "CODEDNA_RELEASE_TAG=${TAG}" \
    "CODEDNA_PRODUCT_WALL_SECONDS=120" > "$WORKER_ENV" || return $?
  chmod 600 "$WORKER_ENV" || return $?
  systemctl restart codedna-validation.service || return $?

  echo "=== Starting Compose stack from immutable digests (no build) ==="
  git -C "$REPO_DIR" checkout --detach "$SHA" || return $?
  CODEDNA_REGISTRY_OWNER="$GHCR_OWNER" \
  CODEDNA_IMAGE_TAG="$TAG" \
  CODEDNA_FRONTEND_IMAGE="$FE" \
  CODEDNA_BACKEND_IMAGE="$BE" \
  CODEDNA_AI_IMAGE="$AI" \
    docker compose --env-file .env.prod -f docker-compose.prod.yml -f docker-compose.single-vm.yml \
    up -d --no-build --pull never --remove-orphans || return $?
}

rollback_to_local_snapshot() {
  echo "=== First-release rollback: restoring pre-deploy local image snapshot ==="
  if [ -z "$PREV_WORKER" ] || [ ! -d "$PREV_WORKER" ] || [ -z "$PREV_SB" ]; then
    echo "ERROR: No restorable pre-deploy validation worker/sandbox snapshot." >&2
    return 1
  fi
  ln -sfn "$PREV_WORKER" "$CURRENT_WORKER" || return $?
  if [ -n "$PREV_SB" ]; then
    printf "%s\n" \
      "CODEDNA_SANDBOX_IMAGE=${PREV_SB}" \
      "CODEDNA_RELEASE_TAG=pre-deploy-snapshot" \
      "CODEDNA_PRODUCT_WALL_SECONDS=120" > "$WORKER_ENV" || return $?
    chmod 600 "$WORKER_ENV" || return $?
  fi
  systemctl restart codedna-validation.service || return $?
  if [ -n "$PREV_GIT_SHA" ]; then
    git -C "$REPO_DIR" checkout --detach "$PREV_GIT_SHA" || return $?
  fi
  CODEDNA_REGISTRY_OWNER="$GHCR_OWNER" \
  CODEDNA_IMAGE_TAG="rollback" \
  CODEDNA_FRONTEND_IMAGE="$PREV_FE" \
  CODEDNA_BACKEND_IMAGE="$PREV_BE" \
  CODEDNA_AI_IMAGE="$PREV_AI" \
    docker compose --env-file .env.prod -f docker-compose.prod.yml -f docker-compose.single-vm.yml \
    up -d --no-build --pull never || return $?
}

recover_on_failure() {
  trap - ERR
  if [ "$ROLLED_BACK" = "true" ]; then
    return 0
  fi
  ROLLED_BACK="true"
  echo "ERROR: Deployment failed for ${IMAGE_TAG}; initiating automatic recovery!" >&2

  local rollback_ok=1
  if [ -n "$ROLLBACK_TAG" ] && [ -n "$RB_FE_REF" ]; then
    echo "=== Rolling back to CI-verified GHCR release ${ROLLBACK_TAG} ===" >&2
    if deploy_manifest "$ROLLBACK_TAG" "$RB_SHA" "$RB_FE_REF" "$RB_BE_REF" "$RB_AI_REF" "$RB_SB_REF" \
       && verify_health; then
      rollback_ok=0
    fi
  elif [ -n "$PREV_FE" ] && [ -n "$PREV_BE" ] && [ -n "$PREV_AI" ]; then
    if rollback_to_local_snapshot && verify_health; then
      rollback_ok=0
    fi
  else
    echo "CRITICAL: No rollback target or local snapshot available!" >&2
    exit 2
  fi

  if [ "$rollback_ok" -eq 0 ]; then
    echo "RECOVERY_SUCCEEDED: Production restored to previous healthy release." >&2
    exit 1
  else
    echo "CRITICAL: Rollback failed! Manual intervention required." >&2
    exit 2
  fi
}

backup_sqlite
snapshot_pre_deploy

trap recover_on_failure ERR

git -C "$REPO_DIR" fetch origin --prune
if [ -n "$GHCR_TOKEN" ]; then
  printf "%s" "$GHCR_TOKEN" | docker login ghcr.io -u "$GHCR_OWNER" --password-stdin
fi

deploy_manifest "$IMAGE_TAG" "$TARGET_SHA" "$TARGET_FE_REF" "$TARGET_BE_REF" "$TARGET_AI_REF" "$TARGET_SB_REF"
if ! verify_health; then
  recover_on_failure
fi

echo "Deployment succeeded and verified for ${IMAGE_TAG} (${TARGET_SHA})."
