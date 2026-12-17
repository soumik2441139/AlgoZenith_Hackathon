"""FastAPI application entry point for CodeDNA AI Intelligence Service."""

from __future__ import annotations

import logging
import re
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import product_router, router
from app.config import Settings, get_settings
from app.intelligence import IntelligencePipeline
from app.providers import BaseAIProvider
from app.schemas import FieldError, StructuredError
from app.security import redact_secrets


def _safe_request_id(request: Request) -> str:
    raw = request.headers.get("X-Request-ID") or ""
    cleaned = re.sub(r"[^A-Za-z0-9_.\-]", "", raw)[:128]
    return cleaned or f"req-{uuid.uuid4().hex[:8]}"


def create_app(
    settings: Settings | None = None,
    provider: BaseAIProvider | None = None,
) -> FastAPI:
    """Build and configure the standalone CodeDNA AI Intelligence FastAPI service."""
    cfg = settings or get_settings()

    logging.basicConfig(
        level=getattr(logging, cfg.ai_log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    from app.security.monitoring import init_ai_sentry_if_configured
    init_ai_sentry_if_configured()

    app = FastAPI(
        title="CodeDNA AI Intelligence Service",
        description=(
            "Adversarial coding intelligence service: problem understanding, C++17 assumption "
            "detection, wrong-approach modeling, validated strategy recommendations, "
            "evidence-grounded explanations, progressive hints, and mistake-aware personalization."
        ),
        version=cfg.service_version,
    )

    app.state.settings = cfg
    app.state.pipeline = IntelligencePipeline(settings=cfg, provider=provider)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        req_id = _safe_request_id(request)
        field_errors = [
            FieldError(
                path=(".".join(str(p) for p in err.get("loc", ())) or "body")[:256],
                message=redact_secrets(str(err.get("msg", "Invalid field")))[:500],
            )
            for err in exc.errors()[:20]
        ]
        err_payload = StructuredError(
            code="INVALID_REQUEST",
            message="Request failed schema validation.",
            request_id=req_id,
            component="ai",
            retryable=False,
            field_errors=field_errors,
        )
        return JSONResponse(status_code=422, content={"error": err_payload.model_dump()})

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        req_id = _safe_request_id(request)
        err_payload = StructuredError(
            code=f"HTTP_{exc.status_code}",
            message=redact_secrets(str(exc.detail))[:500],
            request_id=req_id,
            component="ai",
            retryable=False,
        )
        return JSONResponse(status_code=exc.status_code, content={"error": err_payload.model_dump()})

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        req_id = _safe_request_id(request)
        diag_id = f"diag-{uuid.uuid4().hex[:8]}"
        logging.getLogger("codedna.ai").error(
            "unhandled_error request_id=%s diag_id=%s error_type=%s",
            req_id,
            diag_id,
            type(exc).__name__,
        )
        err_payload = StructuredError(
            code="INTERNAL_SERVICE_ERROR",
            message="An internal error occurred in the AI Intelligence Service.",
            request_id=req_id,
            component="ai",
            retryable=False,
            diagnostic_id=diag_id,
        )
        return JSONResponse(status_code=500, content={"error": err_payload.model_dump()})

    app.include_router(router)
    app.include_router(product_router)
    return app


app = create_app()
