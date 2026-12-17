"""VM-Independent Durable Modal Job Consumer for CodeDNA.

Designed to run as an Azure Container Apps Job (event-driven, scales to zero after
draining queued jobs) or standalone durable consumer — NEVER requires starting the
Azure Validation VM.

Reuses the exact existing CodeDNA execution & durability interface:
  - Claims queued jobs via `POST /api/v1/internal/worker/claim` (`X-Worker-Token`).
  - Obtains cryptographic `lease_token` fencing and sends background lease heartbeats.
  - Executes Programmer Mode (`/api/v1/validate`) and Problem Setter Mode
    (`/api/v1/evaluate-suite`) against a `validation-engine` configured with
    `CODEDNA_EXECUTION_PROVIDER=modal` (either over HTTP or an injected ASGI client).
  - Posts the complete `engine_report` to `POST /api/v1/internal/worker/complete/{job_id}`,
    triggering two-phase durable product finalization (TestResults, Explanations,
    progressive hints, Mistake Memory, MutationReport).
"""

from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.worker_agent import poll_once

try:
    from backend.app.security.monitoring import (  # type: ignore[import-not-found]
        capture_execution_infra_error,
        init_sentry_if_configured,
    )
except ImportError:
    def init_sentry_if_configured(  # type: ignore[misc]
        *,
        dsn: str = "",
        environment: str | None = None,
        release: str | None = None,
        traces_sample_rate: float = 0.0,
        service_name: str = "codedna-modal-consumer",
        **_kwargs: Any,
    ) -> bool:
        resolved_dsn = (dsn or os.environ.get("SENTRY_DSN", "")).strip()
        if not resolved_dsn:
            return False
        try:
            import sentry_sdk  # type: ignore[import-not-found]

            sentry_sdk.init(
                dsn=resolved_dsn,
                environment=environment or os.environ.get("SENTRY_ENVIRONMENT") or os.environ.get("CODEDNA_ENVIRONMENT", "production"),
                release=release or os.environ.get("SENTRY_RELEASE") or os.environ.get("CODEDNA_RELEASE"),
                send_default_pii=False,
                traces_sample_rate=float(traces_sample_rate),
            )
            sentry_sdk.set_tag("service", service_name)
            return True
        except Exception:
            return False

    def capture_execution_infra_error(  # type: ignore[misc]
        exc: BaseException,
        *,
        provider: str = "modal",
        operation: str | None = None,
        job_id: str | None = None,
        extra: dict[str, Any] | None = None,
        **_kwargs: Any,
    ) -> None:
        try:
            import sentry_sdk  # type: ignore[import-not-found]

            with sentry_sdk.push_scope() as scope:
                scope.set_tag("execution.provider", provider)
                if operation:
                    scope.set_tag("execution.operation", operation)
                if job_id:
                    scope.set_tag("job_id", job_id)
                if extra:
                    for k, v in extra.items():
                        scope.set_extra(k, v)
                sentry_sdk.capture_exception(exc)
        except Exception:
            return None

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s codedna.modal_consumer %(message)s")
logger = logging.getLogger("codedna.modal_consumer")


@contextmanager
def local_modal_engine():
    """Own a private engine child for the lifetime of this ACA job execution."""
    engine_dir = REPO_ROOT / "validation-engine"
    provider = os.environ.get("CODEDNA_EXECUTION_PROVIDER", "modal").strip().lower()
    env = {**os.environ, "CODEDNA_EXECUTION_PROVIDER": provider}
    env.setdefault("CODEDNA_PRODUCT_WALL_SECONDS", "120")
    child = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
        "--host", "127.0.0.1", "--port", "8002"], cwd=engine_dir, env=env)
    try:
        for _ in range(40):
            if child.poll() is not None:
                raise RuntimeError(f"Local {provider} engine exited during startup")
            if verify_modal_engine_ready("http://127.0.0.1:8002", timeout=0.5, expected_provider=provider):
                yield "http://127.0.0.1:8002"
                return
            time.sleep(0.25)
        raise RuntimeError(f"Local {provider} engine did not become ready; refusing job claims")
    finally:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)


def verify_modal_engine_ready(
    engine_url: str,
    *,
    engine_client: httpx.Client | None = None,
    timeout: float = 5.0,
    expected_provider: str | None = None,
) -> bool:
    """Verify the target validation-engine is healthy and configured for the expected cloud execution provider."""
    target_provider = (
        expected_provider
        if expected_provider is not None
        else os.environ.get("CODEDNA_EXECUTION_PROVIDER", "modal")
    ).strip().lower() or "modal"
    try:
        url = f"{engine_url.rstrip('/')}/health"
        if engine_client is not None:
            resp = engine_client.get(url, timeout=timeout)
        else:
            resp = httpx.get(url, timeout=timeout)
        if resp.status_code != 200:
            return False
        data = resp.json()
        ready = bool(data.get("sandbox_ready") is True and data.get("execution_provider") == target_provider)
        if not ready:
            logger.warning(
                "Validation engine /health not ready for provider=%s: %s",
                target_provider,
                {k: data.get(k) for k in ("status", "sandbox_ready", "execution_provider", "cleanup_failures")},
            )
        return ready
    except Exception:
        return False


def drain_modal_queue(
    *,
    backend_url: str,
    engine_url: str,
    worker_token: str,
    worker_id: str,
    max_jobs: int = 20,
    http_timeout: float = 150.0,
    heartbeat_interval_seconds: float | None = None,
    backend_client: httpx.Client | None = None,
    engine_client: httpx.Client | None = None,
    expected_provider: str | None = None,
) -> dict[str, Any]:
    """Drain queued validation jobs using the configured cloud execution provider and exit cleanly when empty.

    Fail-closed: refuses to claim jobs if the validation engine does not report
    `sandbox_ready=True` AND `execution_provider == target_provider`.
    """
    target_provider = (
        expected_provider
        if expected_provider is not None
        else os.environ.get("CODEDNA_EXECUTION_PROVIDER", "modal")
    ).strip().lower() or "modal"
    if not verify_modal_engine_ready(engine_url, engine_client=engine_client, expected_provider=target_provider):
        logger.error("Validation engine at %s is not ready or not in %s mode (fail-closed).", engine_url, target_provider)
        return {"ready": False, "processed": 0, "results": []}

    results: list[dict[str, Any]] = []
    for _ in range(max(1, int(max_jobs))):
        res = poll_once(
            backend_url=backend_url,
            engine_url=engine_url,
            worker_token=worker_token,
            worker_id=worker_id,
            http_timeout=http_timeout,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            backend_client=backend_client,
            engine_client=engine_client,
        )
        if res is None:
            break
        results.append(res)
    return {"ready": True, "processed": len(results), "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CodeDNA VM-independent Modal job consumer")
    parser.add_argument("--max-jobs", type=int, default=int(os.getenv("MODAL_CONSUMER_MAX_JOBS", "20")))
    parser.add_argument("--local-engine", action="store_true", help="Start a private engine inside this consumer container")
    args = parser.parse_args(argv)

    backend_url = os.getenv("CODEDNA_BACKEND_URL", "").strip()
    engine_url = os.getenv("CODEDNA_MODAL_ENGINE_URL", os.getenv("VALIDATION_ENGINE_URL", "http://127.0.0.1:8002")).strip()
    worker_token = os.getenv("WORKER_SHARED_SECRET", "").strip()
    worker_id = os.getenv("CODEDNA_WORKER_ID", f"modal-consumer-{socket.gethostname()}")

    init_sentry_if_configured(
        dsn=os.getenv("SENTRY_DSN", ""),
        environment=os.getenv("SENTRY_ENVIRONMENT", "development"),
        release=os.getenv("SENTRY_RELEASE", "") or None,
        traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.05")),
        service_name="codedna-modal-consumer",
    )

    if not backend_url or not worker_token:
        logger.error("CODEDNA_BACKEND_URL and WORKER_SHARED_SECRET are required.")
        return 2

    def drain(url):
        return drain_modal_queue(backend_url=backend_url, engine_url=url,
            worker_token=worker_token, worker_id=worker_id, max_jobs=args.max_jobs)

    try:
        if args.local_engine:
            with local_modal_engine() as local_url:
                summary = drain(local_url)
        else:
            summary = drain(engine_url)
    except Exception as exc:
        capture_execution_infra_error(
            exc,
            provider=os.environ.get("CODEDNA_EXECUTION_PROVIDER", "modal").strip().lower() or "modal",
            operation="cloud_consumer_drain",
            release=os.getenv("SENTRY_RELEASE", "") or None,
            environment=os.getenv("SENTRY_ENVIRONMENT", "development"),
        )
        raise
    if not summary["ready"]:
        return 1
    logger.info("Modal consumer drained %d job(s) and is exiting cleanly.", summary["processed"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
