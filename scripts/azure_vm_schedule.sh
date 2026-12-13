#!/usr/bin/env bash
# Safe operator helper for Architecture A scheduled single-VM lifecycle.
# Usage:
#   ./scripts/azure_vm_schedule.sh start  <resource-group> <vm-name> [health-url]
#   ./scripts/azure_vm_schedule.sh stop   <resource-group> <vm-name>
#   ./scripts/azure_vm_schedule.sh status <resource-group> <vm-name>
set -Eeuo pipefail

ACTION="${1:-}"
RG="${2:-codedna-rg}"
VM="${3:-codedna-vm}"
HEALTH_URL="${4:-}"

case "$ACTION" in
  start)
    echo "Starting VM ${VM} in ${RG}..."
    az vm start --resource-group "$RG" --name "$VM"
    if [ -n "$HEALTH_URL" ]; then
      echo "Polling readiness at ${HEALTH_URL}/api/v1/services/status (max 90s)..."
      for _ in $(seq 1 30); do
        if curl -fsS "${HEALTH_URL}/api/v1/services/status" | grep -q '"sandbox_ready":true'; then
          echo "CodeDNA stack is healthy and sandbox_ready=true."
          exit 0
        fi
        sleep 3
      done
      echo "WARNING: VM started but health endpoint did not report sandbox_ready=true within 90s." >&2
      exit 1
    fi
    ;;
  stop)
    echo "Deallocating VM ${VM} in ${RG} (stops compute billing; OS disk remains billed)..."
    az vm deallocate --resource-group "$RG" --name "$VM"
    echo "VM ${VM} deallocated."
    ;;
  status)
    az vm get-instance-view --resource-group "$RG" --name "$VM" \
      --query '{name:name, size:hardwareProfile.vmSize, powerState:instanceView.statuses[?starts_with(code, `PowerState/`)].displayStatus | [0]}' \
      -o json
    ;;
  *)
    echo "Usage: $0 {start|stop|status} <resource-group> <vm-name> [health-url]" >&2
    exit 2
    ;;
esac
