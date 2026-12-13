"""Outbound-Only Pull Worker Agent for CodeDNA On-Demand Validation VM.

Runs on the private Azure Linux Validation Worker VM alongside `validation-engine` (127.0.0.1:8002).
Never exposes port 8002 or Docker publicly:
  - Pulls queued jobs over HTTPS from Backend using `X-Worker-Token`.
  - Verifies local `sandbox_ready=true` before claiming.
  - Sends periodic lease heartbeats with cryptographic `lease_token` fencing while executing.
  - Executes both Programmer Mode (`/api/v1/validate`) and Problem Setter Mode (`/api/v1/evaluate-suite`)
    with the preserved 120s validation budget (150s HTTP timeout).
  - Posts the complete `engine_report` back to Backend so full CodeDNA workflows (AI explanations,
    progressive hints, counterexamples, session history, Mistake Memory, mutation reports) are preserved.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
from typing import Any

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s codedna.worker %(message)s")
logger = logging.getLogger("codedna.worker")


def check_local_sandbox_ready(
    engine_url: str,
    timeout: float = 5.0,
    *,
    engine_client: httpx.Client | None = None,
) -> bool:
    try:
        if engine_client is not None:
            r = engine_client.get(f"{engine_url.rstrip('/')}/health", timeout=timeout)
        else:
            r = httpx.get(f"{engine_url.rstrip('/')}/health", timeout=timeout)
        return r.status_code == 200 and bool(r.json().get("sandbox_ready") is True)
    except Exception:
        return False


def _heartbeat_loop(
    *,
    backend_url: str,
    headers: dict[str, str],
    job_id: str,
    worker_id: str,
    lease_token: str | None,
    interval_seconds: float,
    stop_event: threading.Event,
    lease_lost_event: threading.Event,
    heartbeat_counter: list[int],
    backend_client: httpx.Client | None = None,
) -> None:
    while not stop_event.wait(interval_seconds):
        try:
            url = f"{backend_url.rstrip('/')}/api/v1/internal/worker/heartbeat/{job_id}"
            payload = {"worker_id": worker_id, "lease_token": lease_token}
            if backend_client is not None:
                resp = backend_client.post(url, headers=headers, json=payload, timeout=15.0)
            else:
                with httpx.Client(timeout=15.0) as client:
                    resp = client.post(url, headers=headers, json=payload)
            if resp.status_code == 409:
                logger.warning("Heartbeat rejected (409 LEASE_LOST) for job %s; fencing token revoked.", job_id)
                lease_lost_event.set()
                return
            resp.raise_for_status()
            heartbeat_counter[0] += 1
        except Exception as exc:
            logger.warning("Heartbeat error for job %s: %s", job_id, exc)


def poll_once(
    *,
    backend_url: str,
    engine_url: str,
    worker_token: str,
    worker_id: str,
    http_timeout: float = 150.0,
    heartbeat_interval_seconds: float | None = None,
    backend_client: httpx.Client | None = None,
    engine_client: httpx.Client | None = None,
) -> dict[str, Any] | None:
    """Claim and process at most one job (bounded concurrency = 1).

    Returns a status dict if a job was claimed, or None if idle/unready.
    """
    if not check_local_sandbox_ready(engine_url, engine_client=engine_client):
        logger.warning("Local validation-engine sandbox not ready; skipping claim.")
        return None

    headers = {"X-Worker-Token": worker_token}
    claim_url = f"{backend_url.rstrip('/')}/api/v1/internal/worker/claim"
    if backend_client is not None:
        claim_resp = backend_client.post(claim_url, headers=headers, json={"worker_id": worker_id}, timeout=30.0)
    else:
        with httpx.Client(timeout=30.0) as ctrl_client:
            claim_resp = ctrl_client.post(claim_url, headers=headers, json={"worker_id": worker_id})
    claim_resp.raise_for_status()
    job = claim_resp.json().get("job")
    if not job:
        return None

    job_id = job["job_id"]
    lease_token = job.get("lease_token")
    lease_seconds = int(job.get("lease_seconds") or 180)
    hb_interval = (
        heartbeat_interval_seconds
        if heartbeat_interval_seconds is not None
        else max(1.0, min(30.0, lease_seconds / 3.0))
    )

    payload_envelope = job.get("payload") or {}
    engine_endpoint = payload_envelope.get("engine_endpoint") or (
        "/api/v1/evaluate-suite" if job.get("mode") == "problem_setter" else "/api/v1/validate"
    )
    engine_payload = payload_envelope.get("engine_payload") or payload_envelope

    t0 = time.monotonic()
    logger.info(
        "Claimed job %s (mode=%s, problem=%s, attempt=%s)",
        job_id,
        job.get("mode"),
        job.get("problem_id"),
        job.get("attempts"),
    )

    stop_hb = threading.Event()
    lease_lost = threading.Event()
    hb_counter = [0]
    hb_thread = threading.Thread(
        target=_heartbeat_loop,
        kwargs={
            "backend_url": backend_url,
            "headers": headers,
            "job_id": job_id,
            "worker_id": worker_id,
            "lease_token": lease_token,
            "interval_seconds": hb_interval,
            "stop_event": stop_hb,
            "lease_lost_event": lease_lost,
            "heartbeat_counter": hb_counter,
            "backend_client": backend_client,
        },
        daemon=True,
    )
    hb_thread.start()

    final_status = "completed"
    engine_report: dict[str, Any] | None = None
    result_summary: dict[str, Any] | None = None
    error_payload: dict[str, Any] | None = None

    try:
        exec_url = f"{engine_url.rstrip('/')}{engine_endpoint}"
        if engine_client is not None:
            val_resp = engine_client.post(exec_url, json=engine_payload, timeout=http_timeout)
        else:
            with httpx.Client(timeout=http_timeout) as exec_client:
                val_resp = exec_client.post(exec_url, json=engine_payload)

        if val_resp.status_code >= 400:
            final_status = "failed"
            error_payload = {
                "code": f"ENGINE_HTTP_{val_resp.status_code}",
                "message": val_resp.text[:500],
                "retryable": val_resp.status_code >= 500,
            }
        else:
            body = val_resp.json()
            engine_report = body
            if job.get("mode") == "problem_setter":
                if not body.get("complete", True) or body.get("error"):
                    final_status = "partially_completed"
                result_summary = {
                    "complete": body.get("complete", True),
                    "detected_mutants": body.get("detected_mutants"),
                    "executable_mutants": body.get("executable_mutants"),
                    "inconclusive_mutants": body.get("inconclusive_mutants"),
                    "mutation_detection_rate": body.get("mutation_detection_rate"),
                    "mutation_detection_rate_available": body.get("mutation_detection_rate_available"),
                    "is_simulated": body.get("is_simulated", False),
                }
            else:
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
    finally:
        stop_hb.set()
        hb_thread.join(timeout=5.0)

    if lease_lost.is_set():
        logger.warning("Skipping completion for job %s because fencing lease was lost mid-run.", job_id)
        return {"job_id": job_id, "status": "lease_lost", "heartbeats_sent": hb_counter[0]}

    elapsed = max(1, int(time.monotonic() - t0))
    complete_url = f"{backend_url.rstrip('/')}/api/v1/internal/worker/complete/{job_id}"
    complete_body = {
        "worker_id": worker_id,
        "lease_token": lease_token,
        "status": final_status,
        "session_id": job.get("session_id"),
        "engine_report": engine_report,
        "result_summary": result_summary,
        "error": error_payload,
        "elapsed_seconds": elapsed,
    }
    if backend_client is not None:
        comp_resp = backend_client.post(complete_url, headers=headers, json=complete_body, timeout=30.0)
    else:
        with httpx.Client(timeout=30.0) as ctrl_client:
            comp_resp = ctrl_client.post(complete_url, headers=headers, json=complete_body)

    if comp_resp.status_code == 409:
        logger.warning("Completion rejected (409 LEASE_LOST) for job %s; stale fencing token.", job_id)
        return {"job_id": job_id, "status": "lease_lost", "heartbeats_sent": hb_counter[0]}

    comp_resp.raise_for_status()
    logger.info(
        "Completed job %s with status=%s in %ds (heartbeats=%d)",
        job_id,
        final_status,
        elapsed,
        hb_counter[0],
    )
    return {
        "job_id": job_id,
        "status": final_status,
        "elapsed_seconds": elapsed,
        "heartbeats_sent": hb_counter[0],
        "response": comp_resp.json(),
    }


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
