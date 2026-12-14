"""Independent Runtime Watchdog & Event-Driven Reconciler for CodeDNA PAYG Worker VM.

Runs on an independent Azure Container Apps Scheduled Job (`*/5 * * * *`) with its own
Managed Identity scoped strictly to `codedna-worker-vm`:

1. Normal Operation (even when Backend ACA has scaled to 0):
   Calls `POST {CODEDNA_BACKEND_URL}/api/v1/internal/worker/reconcile` with `X-Reconciler-Token`.
   This wakes the backend briefly (1-2s), recovers abandoned leases, updates wall-clock runtime
   accounting, restarts the VM if requeued work exists, or deallocates it if idle.

2. Backend-Unavailable Safety Fallback:
   If the backend is unreachable (DB outage, crash, 5xx, network timeout), the watchdog inspects
   the worker VM directly via Azure ARM (`AzureARMVMControlPlane`). If the VM is still running/starting
   and has exceeded `WATCHDOG_MAX_ORPHAN_SECONDS` (default 3600s, persisted across runs in a durable
   state file on Azure Files), the watchdog INDEPENDENTLY deallocates the VM via ARM and verifies
   `deallocated` state so a backend outage can NEVER leave a VM billing indefinitely.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.orchestration.worker_controller import (
    AzureARMVMControlPlane,
    VMControlError,
    VMControlPlane,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s codedna.watchdog %(message)s")
logger = logging.getLogger("codedna.watchdog")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _load_state(state_path: Path | None) -> dict[str, Any]:
    if state_path is None or not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(state_path: Path | None, state: dict[str, Any]) -> None:
    if state_path is None:
        return
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def run_watchdog_tick(
    *,
    backend_url: str,
    reconciler_token: str,
    control_plane: VMControlPlane | None,
    max_orphan_seconds: int = 3600,
    force_deallocate_on_outage: bool = False,
    state_path: Path | None = None,
    backend_client: httpx.Client | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Execute one watchdog reconciliation + fail-safe orphan check."""
    cur = now or _utcnow()
    state = _load_state(state_path)

    # 1. Try normal event-driven backend reconciliation first
    reconcile_error: str | None = None
    if backend_url and reconciler_token:
        url = f"{backend_url.rstrip('/')}/api/v1/internal/worker/reconcile"
        headers = {"X-Reconciler-Token": reconciler_token}
        try:
            if backend_client is not None:
                resp = backend_client.post(url, headers=headers, timeout=30.0)
            else:
                with httpx.Client(timeout=30.0) as client:
                    resp = client.post(url, headers=headers)
            resp.raise_for_status()
            # Backend is healthy; clear any orphan outage timer
            if state.get("orphan_first_seen_utc") is not None:
                state["orphan_first_seen_utc"] = None
                _save_state(state_path, state)
            data = resp.json()
            return {"mode": "backend_reconcile", "ok": True, "reconcile": data}
        except Exception as exc:
            reconcile_error = str(exc)
            logger.warning("Backend reconcile failed (%s); falling back to independent ARM watchdog.", reconcile_error)
    else:
        reconcile_error = "Backend URL or reconciler token not configured"

    # Modal staging has no Azure VM to inspect or deallocate.
    if control_plane is None:
        return {"mode": "backend_reconcile", "ok": False, "error": reconcile_error}

    # 2. Backend unavailable -> independent ARM check & orphan protection
    try:
        power_state = control_plane.get_power_state()
    except Exception as exc:
        return {
            "mode": "arm_fallback",
            "ok": False,
            "action": "arm_check_failed",
            "backend_error": reconcile_error,
            "error": str(exc),
        }

    if power_state == "deallocated":
        state["orphan_first_seen_utc"] = None
        _save_state(state_path, state)
        return {
            "mode": "arm_fallback",
            "ok": True,
            "action": "noop_deallocated",
            "vm_state": "deallocated",
            "backend_error": reconcile_error,
        }

    first_seen_raw = state.get("orphan_first_seen_utc")
    if first_seen_raw:
        first_seen = datetime.fromisoformat(first_seen_raw)
        if first_seen.tzinfo is None:
            first_seen = first_seen.replace(tzinfo=timezone.utc)
    else:
        first_seen = cur
        state["orphan_first_seen_utc"] = first_seen.isoformat()
        _save_state(state_path, state)

    orphan_elapsed = max(0, int((cur - first_seen).total_seconds()))
    if not force_deallocate_on_outage and orphan_elapsed < max_orphan_seconds:
        return {
            "mode": "arm_fallback",
            "ok": True,
            "action": "monitoring_orphan",
            "vm_state": power_state,
            "orphan_elapsed_seconds": orphan_elapsed,
            "max_orphan_seconds": max_orphan_seconds,
            "backend_error": reconcile_error,
        }

    # Exceeded orphan safety ceiling (or forced) -> independently deallocate VM via ARM
    try:
        control_plane.deallocate_vm()
        verified_state = control_plane.get_power_state()
    except (VMControlError, Exception) as exc:
        return {
            "mode": "arm_fallback",
            "ok": False,
            "action": "orphan_deallocate_failed",
            "vm_state": power_state,
            "orphan_elapsed_seconds": orphan_elapsed,
            "backend_error": reconcile_error,
            "error": str(exc),
        }

    if verified_state != "deallocated":
        return {
            "mode": "arm_fallback",
            "ok": False,
            "action": "orphan_deallocate_unverified",
            "vm_state": verified_state,
            "orphan_elapsed_seconds": orphan_elapsed,
            "backend_error": reconcile_error,
        }

    state["orphan_first_seen_utc"] = None
    state["last_forced_deallocate_utc"] = cur.isoformat()
    _save_state(state_path, state)
    return {
        "mode": "arm_fallback",
        "ok": True,
        "action": "orphan_deallocated",
        "vm_state": "deallocated",
        "orphan_elapsed_seconds": orphan_elapsed,
        "backend_error": reconcile_error,
    }


def main() -> int:
    backend_url = os.environ.get("CODEDNA_BACKEND_URL", "").strip()
    reconciler_token = (
        os.environ.get("WORKER_RECONCILER_TOKEN") or os.environ.get("WORKER_SHARED_SECRET") or ""
    ).strip()
    subscription_id = os.environ.get("AZURE_SUBSCRIPTION_ID", "").strip()
    resource_group = os.environ.get("AZURE_RESOURCE_GROUP", "").strip()
    vm_name = os.environ.get("AZURE_WORKER_VM_NAME", "").strip()
    client_id = os.environ.get("AZURE_MANAGED_IDENTITY_CLIENT_ID", "").strip() or None
    max_orphan_seconds = int(os.environ.get("WATCHDOG_MAX_ORPHAN_SECONDS", "3600"))
    state_file = os.environ.get("WATCHDOG_STATE_FILE", "/var/lib/codedna-watchdog/state.json").strip()

    if not backend_url or not reconciler_token:
        logger.error("CODEDNA_BACKEND_URL and WORKER_RECONCILER_TOKEN are required.")
        return 2

    if vm_name and (not subscription_id or not resource_group):
        logger.error("AZURE_SUBSCRIPTION_ID and AZURE_RESOURCE_GROUP are required with AZURE_WORKER_VM_NAME.")
        return 2
    cp = AzureARMVMControlPlane(
        subscription_id=subscription_id,
        resource_group=resource_group,
        vm_name=vm_name,
        client_id=client_id,
    ) if vm_name else None
    result = run_watchdog_tick(
        backend_url=backend_url,
        reconciler_token=reconciler_token,
        control_plane=cp,
        max_orphan_seconds=max_orphan_seconds,
        state_path=Path(state_file) if state_file else None,
    )
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
