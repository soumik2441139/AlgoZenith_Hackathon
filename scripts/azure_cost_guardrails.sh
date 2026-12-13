#!/usr/bin/env bash
# CodeDNA — Operator-Approved Azure Cost Guardrails & Scheduled VM Control
#
# DO NOT RUN WITHOUT EXPLICIT APPROVAL.
# Creates a ₹500/month Azure Cost Management budget (alerts at 25/50/75/90/100%)
# and provides safe deallocate / start helpers (note: OS `shutdown` does NOT stop
# Azure VM compute billing; `az vm deallocate` is required).

set -euo pipefail

RG="${AZURE_RESOURCE_GROUP:-codedna-rg}"
VM="${AZURE_VM_NAME:-codedna-vm}"
ALERT_EMAIL="${COST_ALERT_EMAIL:-}"
ACTION="${1:-help}"

case "$ACTION" in
  create-budget)
    if [ -z "$ALERT_EMAIL" ]; then
      echo "ERROR: Set COST_ALERT_EMAIL before creating the budget." >&2
      exit 1
    fi
    START_DATE=$(date -u +"%Y-%m-01")
    END_DATE=$(date -u -d "+1 year" +"%Y-%m-01")
    echo "Creating ₹500/month budget 'codedna-500-inr-monthly' in ${RG}..."
    az consumption budget create \
      --budget-name "codedna-500-inr-monthly" \
      --resource-group "$RG" \
      --amount 500 \
      --category Cost \
      --time-grain Monthly \
      --start-date "$START_DATE" \
      --end-date "$END_DATE"
    echo "NOTE: Configure 25%/50%/75%/90%/100% + Forecasted email alerts for ${ALERT_EMAIL} in Azure Portal Cost Management -> Budgets."
    ;;
  auto-shutdown)
    SHUTDOWN_UTC="${2:-1830}" # Default 18:30 UTC = 00:00 IST
    echo "Configuring daily Azure auto-shutdown (deallocate) at ${SHUTDOWN_UTC} UTC for ${VM}..."
    az vm auto-shutdown -g "$RG" -n "$VM" --time "$SHUTDOWN_UTC"
    ;;
  deallocate)
    echo "Deallocating ${VM} (stops compute billing; OS disk storage remains billed)..."
    az vm deallocate -g "$RG" -n "$VM"
    ;;
  start)
    echo "Starting ${VM}..."
    az vm start -g "$RG" -n "$VM"
    ;;
  status)
    az vm get-instance-view -g "$RG" -n "$VM" --query "instanceView.statuses[?starts_with(code,'PowerState/')].displayStatus" -o tsv
    ;;
  *)
    echo "Usage: $0 {create-budget|auto-shutdown [HHMM_UTC]|deallocate|start|status}"
    exit 1
    ;;
esac
