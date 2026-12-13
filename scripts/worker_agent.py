"""Outbound-Only Pull Worker Agent for CodeDNA On-Demand Validation VM.

Runs on the private Azure Linux Validation Worker VM alongside `validation-engine` (127.0.0.1:8002).
Never exposes port 8002 or Docker publicly: pulls queued jobs over HTTPS from Backend using
`X-Worker-Token`, verifies local `sandbox_ready=true`, executes with the 120s validation budget
(150s HTTP timeout), and posts results back to Backend.
"""

from __future__ import annotations

import logging
import os
import socket
import sys
import time
from typing import Any

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s codedna.worker %(message)s")
logger = logging.getLogger("codedna.worker")


def check_local_sandbox_ready(engine_url: str, timeout: float = 5.0) -> bool:
    try:
        r = httpx.get(f"{engine_url.rstrip('/')}/health", timeout=timeout)
        return r.status_code == 200 and bool(r.json().get("sandbox_ready") is True)
    except Exception:
        return False


def poll_once(
    *,
    backend_url: str,
    engine_url: str,
    worker_token: str,
    worker_id: str,
    http_timeout: float = 150.0,
) -> bool:
    """Claim and process at most one job (bounded concurrency = 1). Returns True if a job was processed."""
    if not check_local_sandbox_ready(engine_url):
        logger.warning("Local validation-engine sandbox not ready; skipping claim.")
        return False

    headers = {"X-Worker-Token": worker_token}
    with httpx.Client(timeout=30.0) as ctrl_client:
        claim_resp = ctrl_client.post(
            f"{backend_url.rstrip('/')}/api/v1/internal/worker/claim",
            headers=headers,
            json={"worker_id": worker_id},
        )
        claim_resp.raise_for_status()
        job = claim_resp.json().get("job")
        if not job:
            return False

    job_id = job["job_id"]
    t0 = time.monotonic()
    logger.info("Claimed job %s (problem=%s, attempt=%s)", job_id, job["problem_id"], job["attempts"])

    final_status = "completed"
    result_summary: dict[str, Any] | None = None
    error_payload: dict[str, Any] | None = None

    try:
        with httpx.Client(timeout=http_timeout) as exec_client:
            val_resp = exec_client.post(
                f"{engine_url.rstrip('/')}/api/v1/validate",
                json=job["payload"],
            )
            if val_resp.status_code >= 400:
                final_status = "failed"
                error_payload = {
                    "code": f"ENGINE_HTTP_{val_resp.status_code}",
                    "message": val_resp.text[:500],
                    "retryable": val_resp.status_code >= 500,
                }
            else:
                body = val_resp.json()
                verdict = body.get("verdict")
                if verdict in {"inconclusive", "partially_completed"} or body.get("error"):
                    final_status = "partially_completed"
                result_summary = {
                    "verdict": verdict,
                    "tests_requested": body.get("tests_requested"),
                    "tests_generated": body.get("tests_generated"),
                    "tests_executed": body.get("tests_executed"),
                    "tests_passed": body.get("tests_passed"),
                    "tests_failed": body.get("tests_failed"),
                    "tests_inconclusive": body.get("tests_inconclusive"),
                    "duration_ms": body.get("duration_ms"),
                    "is_simulated": body.get("is_simulated", False),
                }
    except Exception as exc:
        final_status = "failed"
        error_payload = {"code": "WORKER_EXECUTION_ERROR", "message": str(exc)[:500], "retryable": True}

    elapsed = max(1, int(time.monotonic() - t0))
    with httpx.Client(timeout=30.0) as ctrl_client:
        ctrl_client.post(
            f"{backend_url.rstrip('/')}/api/v1/internal/worker/complete/{job_id}",
            headers=headers,
            json={
                "worker_id": worker_id,
                "status": final_status,
                "result_summary": result_summary,
                "error": error_payload,
                "elapsed_seconds": elapsed,
            },
        ).raise_for_status()
    logger.info("Completed job %s with status=%s in %ds", job_id, final_status, elapsed)
    return True


def main() -> int:
    backend_url = os.environ.get("CODEDNA_BACKEND_URL", "").strip()
    engine_url = os.environ.get("CODEDNA_LOCAL_ENGINE_URL", "http://127.0.0.1:8002").strip()
    worker_token = os.environ.get("WORKER_SHARED_SECRET", "").strip()
    worker_id = os.environ.get("CODEDNA_WORKER_ID", socket.gethostname())
    poll_interval = float(os.environ.get("WORKER_POLL_INTERVAL_SECONDS", "3"))

    if not backend_url or not worker_token:
        logger.error("CODEDNA_BACKEND_URL and WORKER_SHARED_SECRET are required.")
        return 2

    logger.info("Starting pull worker %s -> %s (local engine %s)", worker_id, backend_url, engine_url)
    while True:
        try:
            did_work = poll_once(
                backend_url=backend_url,
                engine_url=engine_url,
                worker_token=worker_token,
                worker_id=worker_id,
            )
            if not did_work:
                time.sleep(poll_interval)
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            logger.warning("Worker poll error: %s", exc)
            time.sleep(poll_interval * 2)


if __name__ == "__main__":
    raise SystemExit(main())
