"""CodeDNA Main Application Backend (FastAPI)."""

from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from sqlalchemy import desc, text
from sqlalchemy.orm import Session

from backend.app.adapters.service_adapters import (
    AIServiceAdapter,
    ServiceUnavailableError,
    ValidationEngineAdapter,
)
from backend.app.auth.security import (
    ANON_COOKIE_NAME,
    AUTH_COOKIE_NAME,
    clear_session_cookie,
    create_server_session,
    ensure_profile,
    hash_password,
    rate_limiter,
    require_verified_user,
    reserve_persistent_quota,
    resolve_actor,
    resolve_client_ip,
    set_session_cookie,
    verify_csrf_origin,
    verify_password,
)
from backend.app.config.provider_capabilities import (
    is_remote_execution_provider,
    requires_consumer_dispatch,
)
from backend.app.config.settings import settings
from backend.app.orchestration.workflow import (
    run_problem_setter_evaluation,
    run_programmer_validation,
)
from backend.app.schemas.contracts import (
    AuthLoginRequest,
    AuthRegisterRequest,
    MAX_MUTANT_COUNT,
    MAX_TEST_COUNT,
    MistakeUpdateRequest,
    ProblemCreateRequest,
    RevalidateRequest,
    SCHEMA_VERSION,
    TestSuiteEvaluateRequest,
    ValidationSessionRequest,
)
from database.db import get_db, init_db
from database.models import (
    AIAnalysisRecord,
    MistakeEntity,
    MutationReportRecord,
    Problem,
    SubmissionRecord,
    TestResultRecord,
    UserAccount,
    UserSession,
    ValidationSession,
)


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from backend.app.security.monitoring import init_sentry_if_configured

    deployment_mode = (os.getenv("CODEDNA_ENVIRONMENT") or settings.sentry_environment).strip().lower()
    public_app = settings.app_public_url.strip().lower().startswith("https://app.codedna.in")
    if deployment_mode in {"staging", "production"} or public_app:
        if not settings.cookie_secure or not settings.email_verification_required or settings.allow_anonymous_demo:
            raise RuntimeError("Secure deployment requires secure cookies, email verification, and no anonymous demo.")

    init_sentry_if_configured(
        dsn=settings.sentry_dsn,
        environment=settings.sentry_environment,
        release=settings.sentry_release or SCHEMA_VERSION,
        traces_sample_rate=settings.sentry_traces_sample_rate,
        service_name="codedna-backend",
    )
    init_db()
    yield


app = FastAPI(
    docs_url=None if settings.cookie_secure else "/docs",
    redoc_url=None if settings.cookie_secure else "/redoc",
    openapi_url=None if settings.cookie_secure else "/openapi.json",
    title="CodeDNA Application Backend",
    version=SCHEMA_VERSION,
    description=(
        "Product gateway and workflow orchestrator for CodeDNA — "
        "Adversarial Test Design and Offline Solution Validation Framework."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _no_store_api_responses(request: Request, call_next):
    """Prevent shared/proxy/browser caching of authenticated API responses and strip spoofable identity headers."""
    response = await call_next(request)
    if request.url.path.startswith("/api/") and request.url.path != "/api/v1/health":
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers.setdefault("Vary", "Cookie")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


def _get_adapters() -> tuple[AIServiceAdapter, ValidationEngineAdapter]:
    return AIServiceAdapter(settings), ValidationEngineAdapter(settings)


def _serialize_problem(p: Problem, include_mutants: bool = True) -> dict[str, Any]:
    data = {
        "schema_version": SCHEMA_VERSION,
        "problem_id": p.problem_id,
        "title": p.title,
        "difficulty": p.difficulty,
        "category": p.category,
        "statement": p.statement,
        "input_format": p.input_format,
        "output_format": p.output_format,
        "constraints": p.constraints or [],
        "formal_schema": p.formal_schema or {},
        "sample_cases": p.sample_cases or [],
        "default_strategies": p.default_strategies or [],
        "supported_languages": p.supported_languages or ["cpp17"],
        "flawed_candidate": p.flawed_candidate or "",
        "is_curated": p.is_curated,
    }
    if include_mutants:
        data["extra_mutants"] = p.extra_mutants or []
    return data


def _serialize_mistake(m: MistakeEntity) -> dict[str, Any]:
    return {
        "mistake_id": m.mistake_id,
        "fingerprint": m.fingerprint,
        "profile_id": m.profile_id,
        "category": m.category,
        "problem_id": m.problem_id,
        "submission_id": m.submission_id,
        "session_id": m.session_id,
        "last_session_id": m.last_session_id,
        "affected_problems": m.affected_problems or [],
        "counterexample_input": m.counterexample_input,
        "verified_behavior": m.verified_behavior,
        "inferred_explanation": m.inferred_explanation,
        "hints": m.hints or [],
        "classification_status": m.classification_status,
        "correction_status": m.correction_status,
        "recurrence_count": m.recurrence_count,
        "is_simulated": m.is_simulated,
        "first_observed_at": m.first_observed_at.isoformat() if m.first_observed_at else None,
        "last_observed_at": m.last_observed_at.isoformat() if m.last_observed_at else None,
    }


def _serialize_session(db: Session, s: ValidationSession, include_details: bool = True) -> dict[str, Any]:
    problem = db.get(Problem, s.problem_id)
    payload: dict[str, Any] = {
        "session_id": s.session_id,
        "submission_id": s.submission_id,
        "problem_id": s.problem_id,
        "problem_title": problem.title if problem else s.problem_id,
        "profile_id": s.profile_id,
        "mode": s.mode,
        "workflow_status": s.workflow_status,
        "verdict": s.verdict,
        "config": s.config or {},
        "stages": s.stages or [],
        "service_status": s.service_status or {},
        "summary_metrics": s.summary_metrics or {},
        "explanation": s.explanation,
        "error": s.error,
        "is_simulated": s.is_simulated,
        "data_source": s.data_source,
        "started_at": s.started_at.isoformat() if s.started_at else None,
        "completed_at": s.completed_at.isoformat() if s.completed_at else None,
    }
    if include_details:
        if s.submission_id:
            sub = db.get(SubmissionRecord, s.submission_id)
            if sub:
                payload["submission"] = {
                    "submission_id": sub.submission_id,
                    "revision_number": sub.revision_number,
                    "parent_submission_id": sub.parent_submission_id,
                    "language": sub.language,
                    "label": sub.label,
                    "source_code": sub.source_code,
                    "created_at": sub.created_at.isoformat() if sub.created_at else None,
                }
        tests = (
            db.query(TestResultRecord)
            .filter(TestResultRecord.session_id == s.session_id)
            .order_by(TestResultRecord.id.asc())
            .all()
        )
        payload["results"] = [
            {
                "test_id": t.test_id,
                "strategy_id": t.strategy_id,
                "input_data": t.input_data,
                "expected_output": t.expected_output,
                "actual_output": t.actual_output,
                "verdict": t.verdict,
                "execution_status": t.execution_status,
                "runtime_ms": t.runtime_ms,
                "memory_kb": t.memory_kb,
                "diagnostics": t.diagnostics,
                "counterexample": t.counterexample,
            }
            for t in tests
        ]
        analyses = (
            db.query(AIAnalysisRecord)
            .filter(AIAnalysisRecord.session_id == s.session_id)
            .order_by(AIAnalysisRecord.id.desc())
            .all()
        )
        payload["ai_analysis"] = analyses[0].payload if analyses else None

        mut = db.query(MutationReportRecord).filter(MutationReportRecord.session_id == s.session_id).first()
        if mut:
            payload["mutation_report"] = {
                "schema_version": SCHEMA_VERSION,
                "total_mutants": mut.total_mutants,
                "executable_mutants": mut.executable_mutants,
                "compilation_invalid_mutants": mut.compilation_invalid_mutants,
                "detected_mutants": mut.detected_mutants,
                "surviving_mutants": mut.surviving_mutants,
                "inconclusive_mutants": mut.inconclusive_mutants,
                "complete": mut.complete,
                "mutation_detection_rate_available": mut.mutation_detection_rate_available,
                "mutation_detection_rate": mut.mutation_detection_rate,
                "tests_generated": mut.tests_generated,
                "tests_executed": mut.tests_executed,
                "mutants": mut.mutants or [],
                "matrix": mut.matrix or [],
                "diagnostics": mut.diagnostics,
                "is_simulated": mut.is_simulated,
                "data_source": mut.data_source,
            }
    return payload


@app.get("/api/v1/health")
async def health():
    return {
        "status": "ok",
        "service": "codedna-backend",
        "schema_version": SCHEMA_VERSION,
    }


@app.post("/api/v1/auth/register", status_code=201)
async def auth_register(
    req: AuthRegisterRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="register", limit=5, window_seconds=300)
    email = req.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail={"code": "INVALID_EMAIL", "message": "Enter a valid email address."})

    existing = db.query(UserAccount).filter(UserAccount.email == email).first()
    if existing:
        # Allow legitimate owners of an unverified account (exact matching password) to recover
        # their pending signup OTP challenge if they closed the tab / lost sessionStorage.
        if (
            not existing.email_verified
            and existing.is_active
            and settings.email_verification_required
            and settings.email_verification_method == "otp"
            and verify_password(req.password, existing.password_hash)
        ):
            from backend.app.email.crypto import OutboxCryptoConfigError, validate_otp_production_secrets
            from backend.app.email.otp_service import OTP_PURPOSE_SIGNUP, OTPIssueError, issue_otp_challenge, mask_email
            from backend.app.email.resend_service import dispatch_delivery_nonblocking

            try:
                validate_otp_production_secrets(settings)
                issued = issue_otp_challenge(
                    db,
                    user=existing,
                    purpose=OTP_PURPOSE_SIGNUP,
                    cfg=settings,
                    is_resend=True,
                    dispatch_immediately=False,
                    preclaim_for_async=True,
                )
            except OutboxCryptoConfigError as exc:
                raise HTTPException(
                    status_code=503,
                    detail={"code": "EMAIL_OTP_NOT_CONFIGURED", "message": "Email OTP verification is temporarily unavailable."},
                ) from exc
            except OTPIssueError as exc:
                headers = {"Retry-After": str(exc.retry_after_seconds)} if exc.retry_after_seconds else None
                raise HTTPException(
                    status_code=exc.status_code,
                    detail={"code": exc.code, "message": exc.message},
                    headers=headers,
                ) from exc

            bind = db.get_bind()
            delivery_id = issued.delivery.delivery_id
            resp_payload = {
                "authenticated": False,
                "is_anonymous": False,
                "verification_required": True,
                "verification_method": "email_otp",
                "email_verified": False,
                "challenge_id": issued.challenge.challenge_id,
                "email_masked": mask_email(existing.email),
                "expires_in": issued.expires_in,
                "resend_available_in": issued.resend_available_in,
                "user_id": existing.user_id,
                "email": existing.email,
                "display_name": existing.display_name,
                "message": "Verification email requested. Enter the 6-digit code sent to your email.",
            }
            # Release pooled DB connection BEFORE spawning worker-thread DB session (prevents pool self-deadlock)
            db.close()
            sent_now, delivery_status = await dispatch_delivery_nonblocking(
                delivery_id,
                bind=bind,
                cfg=settings,
            )
            resp_payload["email_delivery_status"] = delivery_status
            resp_payload["email_dispatched"] = sent_now
            return resp_payload
        raise HTTPException(status_code=409, detail={"code": "EMAIL_ALREADY_REGISTERED", "message": "An account with this email already exists."})

    try:
        pw_hash = hash_password(req.password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PASSWORD", "message": str(exc)}) from exc

    if settings.email_verification_required and settings.email_verification_method == "otp":
        from backend.app.email.crypto import OutboxCryptoConfigError, validate_otp_production_secrets

        try:
            validate_otp_production_secrets(settings)
        except OutboxCryptoConfigError as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "EMAIL_OTP_NOT_CONFIGURED",
                    "message": "Email OTP verification is temporarily unavailable.",
                },
            ) from exc

    user_id = f"usr_{uuid.uuid4().hex[:12]}"
    profile_id = user_id
    ensure_profile(db, profile_id, req.display_name.strip())
    account = UserAccount(
        user_id=user_id,
        email=email,
        display_name=req.display_name.strip(),
        password_hash=pw_hash,
        profile_id=profile_id,
        is_active=True,
        email_verified=not settings.email_verification_required,
        email_verified_at=(datetime.now(timezone.utc) if not settings.email_verification_required else None),
    )
    db.add(account)
    db.flush()

    if settings.email_verification_required:
        if settings.email_verification_method == "otp":
            from backend.app.email.otp_service import (
                OTP_PURPOSE_SIGNUP,
                OTPIssueError,
                issue_otp_challenge,
                mask_email,
            )
            from backend.app.email.resend_service import dispatch_delivery_nonblocking

            try:
                issued = issue_otp_challenge(
                    db,
                    user=account,
                    purpose=OTP_PURPOSE_SIGNUP,
                    cfg=settings,
                    is_resend=False,
                    dispatch_immediately=False,
                    preclaim_for_async=True,
                )
            except OTPIssueError as exc:
                db.rollback()
                headers = {"Retry-After": str(exc.retry_after_seconds)} if exc.retry_after_seconds else None
                raise HTTPException(
                    status_code=exc.status_code,
                    detail={"code": exc.code, "message": exc.message},
                    headers=headers,
                ) from exc
            bind = db.get_bind()
            delivery_id = issued.delivery.delivery_id
            resp_payload = {
                "authenticated": False,
                "is_anonymous": False,
                "verification_required": True,
                "verification_method": "email_otp",
                "email_verified": False,
                "challenge_id": issued.challenge.challenge_id,
                "email_masked": mask_email(account.email),
                "expires_in": issued.expires_in,
                "resend_available_in": issued.resend_available_in,
                "user_id": account.user_id,
                "email": account.email,
                "display_name": account.display_name,
                "message": "Verification email requested. Enter the 6-digit code sent to your email.",
            }
            # Release pooled DB connection BEFORE spawning worker-thread DB session (prevents pool self-deadlock)
            db.close()
            sent_now, delivery_status = await dispatch_delivery_nonblocking(
                delivery_id,
                bind=bind,
                cfg=settings,
            )
            resp_payload["email_delivery_status"] = delivery_status
            resp_payload["email_dispatched"] = sent_now
            return resp_payload

        from backend.app.email.crypto import OutboxCryptoConfigError
        from backend.app.email.resend_service import (
            EmailQuotaExceededError,
            dispatch_delivery_nonblocking,
            enqueue_and_try_send_verification,
        )

        try:
            _, delivery, _ = enqueue_and_try_send_verification(
                db, user=account, cfg=settings, dispatch_immediately=False
            )
        except OutboxCryptoConfigError as exc:
            db.rollback()
            raise HTTPException(
                status_code=503,
                detail={"code": "EMAIL_OUTBOX_NOT_CONFIGURED", "message": "Email verification is temporarily unavailable."},
            ) from exc
        except EmailQuotaExceededError as exc:
            db.rollback()
            raise HTTPException(
                status_code=429,
                detail={"code": "EMAIL_QUOTA_EXCEEDED", "message": "Email delivery capacity is temporarily exhausted. Please try again later."},
            ) from exc
        bind = db.get_bind()
        delivery_id = delivery.delivery_id
        resp_payload = {
            "authenticated": False,
            "is_anonymous": False,
            "verification_required": True,
            "verification_method": "email_link",
            "email_verified": False,
            "user_id": account.user_id,
            "email": account.email,
            "display_name": account.display_name,
            "message": "Account created. Check your email for your single-use verification link.",
        }
        db.close()
        try:
            sent_now, delivery_status = await dispatch_delivery_nonblocking(
                delivery_id, bind=bind, cfg=settings
            )
        except Exception:
            sent_now, delivery_status = False, "pending"
        resp_payload["email_delivery_status"] = delivery_status
        resp_payload["email_dispatched"] = sent_now
        return resp_payload

    _, raw_token = create_server_session(
        db,
        profile_id=profile_id,
        user_id=user_id,
        is_anonymous=False,
        ttl_hours=settings.session_ttl_hours,
    )
    clear_session_cookie(response, ANON_COOKIE_NAME)
    set_session_cookie(
        response,
        name=AUTH_COOKIE_NAME,
        raw_token=raw_token,
        max_age_seconds=settings.session_ttl_hours * 3600,
    )
    return {
        "authenticated": True,
        "is_anonymous": False,
        "verification_required": False,
        "email_verified": account.email_verified,
        "user_id": account.user_id,
        "email": account.email,
        "display_name": account.display_name,
    }


@app.post("/api/v1/auth/verify-email")
async def auth_verify_email(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    from backend.app.email.resend_service import (
        dispatch_delivery_in_fresh_session,
        enqueue_and_try_send_confirmation,
        verify_email_token,
    )

    rate_limiter.check(request, bucket="verify_email", limit=20, window_seconds=300)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    raw_token = str(body.get("token") or request.query_params.get("token") or "").strip()
    user, reason = verify_email_token(db, raw_token=raw_token)
    if reason != "verified" or user is None:
        status_code = 410 if reason in {"expired", "already_used", "invalidated"} else 400
        raise HTTPException(
            status_code=status_code,
            detail={"code": f"EMAIL_TOKEN_{reason.upper()}", "message": f"Verification link is {reason.replace('_', ' ')}."},
        )
    db.commit()
    try:
        confirm_delivery, _ = enqueue_and_try_send_confirmation(
            db, user=user, cfg=settings, dispatch_immediately=False
        )
        background_tasks.add_task(
            dispatch_delivery_in_fresh_session,
            confirm_delivery.delivery_id,
            bind=db.get_bind(),
            cfg=settings,
        )
    except Exception:
        db.rollback()
    return {
        "verified": True,
        "email_verified": True,
        "email": user.email,
        "message": "Email address verified. You may now sign in.",
    }


@app.post("/api/v1/auth/resend-verification")
async def auth_resend_verification(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    from backend.app.email.resend_service import (
        EmailQuotaExceededError,
        dispatch_delivery_in_fresh_session,
        enqueue_and_try_send_verification,
    )

    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="resend_verification", limit=3, window_seconds=300)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    # When OTP mode is active, do not allow legacy link resends to bypass OTP cooldowns/limits
    if settings.email_verification_method != "otp":
        email = str(body.get("email") or "").strip().lower()
        if email and EMAIL_RE.match(email):
            account = db.query(UserAccount).filter(UserAccount.email == email, UserAccount.is_active.is_(True)).first()
            if account is not None and not account.email_verified:
                try:
                    _, delivery, _ = enqueue_and_try_send_verification(
                        db, user=account, is_reminder=True, cfg=settings, dispatch_immediately=False
                    )
                    if delivery.status == "pending":
                        background_tasks.add_task(
                            dispatch_delivery_in_fresh_session,
                            delivery.delivery_id,
                            bind=db.get_bind(),
                            cfg=settings,
                        )
                except EmailQuotaExceededError:
                    db.rollback()
    # Always return a generic non-enumerating response regardless of account existence.
    return {
        "accepted": True,
        "message": "If an unverified account exists for this email, a new verification link has been queued.",
    }


@app.post("/api/v1/auth/verify-otp")
async def auth_verify_otp(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    from backend.app.email.crypto import OutboxCryptoConfigError
    from backend.app.email.otp_service import (
        OTP_PURPOSE_SIGNUP,
        send_signup_verified_confirmation,
        verify_otp_challenge,
    )

    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="verify_otp", limit=20, window_seconds=300)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    challenge_id = str(body.get("challenge_id") or "").strip()
    otp = str(body.get("otp") or "").strip()
    if not challenge_id or len(otp) != 6 or not otp.isdigit():
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_OTP_FORMAT", "message": "Enter a valid 6-digit numeric verification code."},
        )

    try:
        res = verify_otp_challenge(
            db,
            challenge_id=challenge_id,
            otp=otp,
            expected_purpose=OTP_PURPOSE_SIGNUP,
            cfg=settings,
        )
    except OutboxCryptoConfigError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "EMAIL_OTP_NOT_CONFIGURED", "message": "Email OTP verification is temporarily unavailable."},
        ) from exc

    if not res.ok or res.user is None:
        status_map = {
            "invalid_code": 400,
            "not_found": 400,
            "expired": 410,
            "already_used": 410,
            "invalidated": 410,
            "max_attempts": 429,
            "cumulative_limit": 429,
        }
        msg_map = {
            "invalid_code": "Incorrect verification code. Please check your email and try again.",
            "not_found": "Verification challenge is invalid or unavailable.",
            "expired": "Verification code has expired. Request a new code to continue.",
            "already_used": "This verification code has already been used.",
            "invalidated": "This verification code is no longer valid. Use the latest code sent to your email.",
            "max_attempts": "Maximum verification attempts reached. Request a new verification code.",
            "cumulative_limit": "Too many failed verification attempts. Please wait before trying again.",
        }
        detail: dict[str, Any] = {
            "code": f"OTP_{res.reason.upper()}",
            "message": msg_map.get(res.reason, "Verification failed."),
        }
        if res.remaining_attempts is not None:
            detail["remaining_attempts"] = res.remaining_attempts
        raise HTTPException(status_code=status_map.get(res.reason, 400), detail=detail)

    # Rotate any pre-authentication anonymous session before issuing authenticated session
    clear_session_cookie(response, ANON_COOKIE_NAME)
    _, raw_token = create_server_session(
        db,
        profile_id=res.user.profile_id,
        user_id=res.user.user_id,
        is_anonymous=False,
        ttl_hours=settings.session_ttl_hours,
    )
    set_session_cookie(
        response,
        name=AUTH_COOKIE_NAME,
        raw_token=raw_token,
        max_age_seconds=settings.session_ttl_hours * 3600,
    )
    confirm_delivery_id = send_signup_verified_confirmation(
        db, user=res.user, cfg=settings, dispatch_immediately=False
    )
    if confirm_delivery_id:
        from backend.app.email.resend_service import dispatch_delivery_in_fresh_session

        background_tasks.add_task(
            dispatch_delivery_in_fresh_session,
            confirm_delivery_id,
            bind=db.get_bind(),
            cfg=settings,
        )
    return {
        "verified": True,
        "authenticated": True,
        "is_anonymous": False,
        "email_verified": True,
        "user_id": res.user.user_id,
        "email": res.user.email,
        "display_name": res.user.display_name,
        "message": "Email successfully verified.",
    }


@app.post("/api/v1/auth/resend-otp")
async def auth_resend_otp(
    request: Request,
    db: Session = Depends(get_db),
):
    from backend.app.email.crypto import OutboxCryptoConfigError
    from backend.app.email.otp_service import (
        OTP_PURPOSE_SIGNUP,
        OTPIssueError,
        issue_otp_challenge,
        mask_email,
    )
    from database.models import EmailOTPChallenge

    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="resend_otp", limit=10, window_seconds=900)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    challenge_id = str(body.get("challenge_id") or "").strip()
    if not challenge_id:
        raise HTTPException(
            status_code=422,
            detail={"code": "MISSING_CHALLENGE_ID", "message": "A valid challenge_id is required."},
        )

    existing = db.get(EmailOTPChallenge, challenge_id)
    # Restrict resend-otp strictly to active/expired signup challenges so password-reset
    # synthetic challenge IDs cannot be probed as an account-enumeration or masked-email oracle.
    if (
        existing is None
        or existing.purpose != OTP_PURPOSE_SIGNUP
        or existing.used_at is not None
        or (existing.invalidated_at is not None and existing.invalidation_reason not in {"expired", "max_attempts", "max_attempts_exceeded"})
    ):
        raise HTTPException(
            status_code=400,
            detail={"code": "OTP_CHALLENGE_NOT_FOUND", "message": "Verification challenge is invalid or unavailable."},
        )
    account = db.get(UserAccount, existing.user_id)
    if account is None or not account.is_active:
        raise HTTPException(
            status_code=400,
            detail={"code": "OTP_CHALLENGE_NOT_FOUND", "message": "Verification challenge is invalid or unavailable."},
        )
    if existing.purpose == OTP_PURPOSE_SIGNUP and account.email_verified:
        raise HTTPException(
            status_code=409,
            detail={"code": "EMAIL_ALREADY_VERIFIED", "message": "This account is already verified. Please sign in."},
        )

    try:
        issued = issue_otp_challenge(
            db,
            user=account,
            purpose=existing.purpose,
            cfg=settings,
            is_resend=True,
            dispatch_immediately=False,
            preclaim_for_async=True,
        )
    except OutboxCryptoConfigError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "EMAIL_OTP_NOT_CONFIGURED", "message": "Email OTP verification is temporarily unavailable."},
        ) from exc
    except OTPIssueError as exc:
        headers = {"Retry-After": str(exc.retry_after_seconds)} if exc.retry_after_seconds else None
        raise HTTPException(
            status_code=exc.status_code,
            detail={
                "code": exc.code,
                "message": exc.message,
                **({"retry_after_seconds": exc.retry_after_seconds} if exc.retry_after_seconds else {}),
            },
            headers=headers,
        ) from exc

    from backend.app.email.resend_service import dispatch_delivery_nonblocking

    bind = db.get_bind()
    delivery_id = issued.delivery.delivery_id
    resp_payload = {
        "accepted": True,
        "challenge_id": issued.challenge.challenge_id,
        "email_masked": mask_email(account.email),
        "expires_in": issued.expires_in,
        "resend_available_in": issued.resend_available_in,
        "message": "A new verification code has been requested.",
    }
    # Release pooled DB connection BEFORE spawning worker-thread DB session (prevents pool self-deadlock)
    db.close()
    sent_now, delivery_status = await dispatch_delivery_nonblocking(
        delivery_id,
        bind=bind,
        cfg=settings,
    )
    resp_payload["email_delivery_status"] = delivery_status
    resp_payload["email_dispatched"] = sent_now
    return resp_payload


@app.post("/api/v1/auth/forgot-password")
async def auth_forgot_password(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    from backend.app.email.crypto import OutboxCryptoConfigError, validate_otp_production_secrets
    from backend.app.email.otp_service import OTP_PURPOSE_PASSWORD_RESET, OTPIssueError, issue_otp_challenge
    from backend.app.email.resend_service import dispatch_delivery_in_fresh_session

    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="forgot_password", limit=5, window_seconds=900)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    email = str(body.get("email") or "").strip().lower()
    if not email or not EMAIL_RE.match(email):
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_EMAIL", "message": "Enter a valid email address."},
        )

    try:
        validate_otp_production_secrets(settings)
    except OutboxCryptoConfigError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "EMAIL_OTP_NOT_CONFIGURED", "message": "Password recovery is temporarily unavailable."},
        ) from exc

    # Opaque fallback challenge ID prevents account enumeration while preserving identical response shape
    challenge_id = f"otp_{uuid.uuid4().hex[:16]}"
    expires_in = max(60, int(settings.email_otp_ttl_seconds))
    resend_in = max(30, int(settings.email_otp_resend_cooldown_seconds))

    account = db.query(UserAccount).filter(UserAccount.email == email, UserAccount.is_active.is_(True)).first()
    if account is not None:
        try:
            issued = issue_otp_challenge(
                db,
                user=account,
                purpose=OTP_PURPOSE_PASSWORD_RESET,
                cfg=settings,
                is_resend=False,
                dispatch_immediately=False,
                preclaim_for_async=True,
            )
            challenge_id = issued.challenge.challenge_id
            expires_in = issued.expires_in
            resend_in = issued.resend_available_in
            # Dispatch off-critical-path in a fresh DB session to eliminate event-loop blocking
            # AND remove the Resend HTTP timing side-channel between known & unknown emails.
            background_tasks.add_task(
                dispatch_delivery_in_fresh_session,
                issued.delivery.delivery_id,
                bind=db.get_bind(),
                cfg=settings,
            )
        except OTPIssueError:
            # Never disclose account-specific rate limit or existence on forgot-password
            pass

    return {
        "accepted": True,
        "challenge_id": challenge_id,
        "expires_in": expires_in,
        "resend_available_in": resend_in,
        "message": "If an account exists for that email, a 6-digit password reset code has been requested.",
    }


@app.post("/api/v1/auth/verify-reset-otp")
async def auth_verify_reset_otp(
    request: Request,
    db: Session = Depends(get_db),
):
    from backend.app.email.crypto import OutboxCryptoConfigError
    from backend.app.email.otp_service import OTP_PURPOSE_PASSWORD_RESET, verify_otp_challenge

    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="verify_reset_otp", limit=20, window_seconds=300)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    challenge_id = str(body.get("challenge_id") or "").strip()
    otp = str(body.get("otp") or "").strip()
    if not challenge_id or len(otp) != 6 or not otp.isdigit():
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_OTP_FORMAT", "message": "Enter a valid 6-digit numeric reset code."},
        )

    try:
        res = verify_otp_challenge(
            db,
            challenge_id=challenge_id,
            otp=otp,
            expected_purpose=OTP_PURPOSE_PASSWORD_RESET,
            cfg=settings,
        )
    except OutboxCryptoConfigError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "EMAIL_OTP_NOT_CONFIGURED", "message": "Password recovery is temporarily unavailable."},
        ) from exc

    if not res.ok or not res.reset_token:
        # Uniform 400 error shape (no 429 vs 400 or remaining_attempts distinction) prevents
        # account enumeration even after 5 attempts against synthetic forgot-password IDs.
        raise HTTPException(
            status_code=400,
            detail={
                "code": "RESET_OTP_INVALID_OR_EXPIRED",
                "message": "Invalid or expired password reset code.",
            },
        )

    return {
        "verified": True,
        "reset_token": res.reset_token,
        "expires_in": res.reset_expires_in,
        "message": "Reset code verified. You may now set a new password.",
    }


@app.post("/api/v1/auth/reset-password")
async def auth_reset_password(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    from backend.app.email.otp_service import consume_password_reset_authorization
    from backend.app.email.resend_service import dispatch_delivery_in_fresh_session
    from database.models import EmailDeliveryOutbox

    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="reset_password", limit=10, window_seconds=300)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    reset_token = str(body.get("reset_token") or "").strip()
    new_password = str(body.get("new_password") or "")
    if len(new_password) < 8:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_PASSWORD", "message": "Password must be at least 8 characters."},
        )
    try:
        pw_hash = hash_password(new_password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PASSWORD", "message": str(exc)}) from exc

    user, reason = consume_password_reset_authorization(
        db,
        raw_reset_token=reset_token,
        new_password_hash=pw_hash,
        cfg=settings,
        dispatch_confirmation_immediately=False,
    )
    if reason != "reset" or user is None:
        status_code = 410 if reason in {"expired", "already_used"} else 400
        raise HTTPException(
            status_code=status_code,
            detail={"code": f"PASSWORD_RESET_{reason.upper()}", "message": "Password reset authorization is invalid or expired."},
        )

    pending_confirm = (
        db.query(EmailDeliveryOutbox)
        .filter(
            EmailDeliveryOutbox.user_id == user.user_id,
            EmailDeliveryOutbox.template_name == "password_reset_confirmed",
            EmailDeliveryOutbox.status == "pending",
        )
        .order_by(desc(EmailDeliveryOutbox.created_at))
        .first()
    )
    if pending_confirm is not None:
        background_tasks.add_task(
            dispatch_delivery_in_fresh_session,
            pending_confirm.delivery_id,
            bind=db.get_bind(),
            cfg=settings,
        )

    clear_session_cookie(response, AUTH_COOKIE_NAME)
    clear_session_cookie(response, ANON_COOKIE_NAME)
    return {
        "reset": True,
        "message": "Password updated and all prior sessions revoked. Please sign in with your new password.",
    }


@app.post("/api/v1/webhooks/resend")
async def resend_webhook(request: Request, db: Session = Depends(get_db)):
    from backend.app.email.resend_service import process_resend_webhook_event, verify_resend_webhook_signature

    raw_body = await request.body()
    svix_id = request.headers.get("svix-id", "")
    svix_ts = request.headers.get("svix-timestamp", "")
    svix_sig = request.headers.get("svix-signature", "")
    if not verify_resend_webhook_signature(
        raw_body=raw_body,
        svix_id=svix_id,
        svix_timestamp=svix_ts,
        svix_signature=svix_sig,
        webhook_secret=settings.resend_webhook_secret,
    ):
        raise HTTPException(
            status_code=401,
            detail={"code": "INVALID_WEBHOOK_SIGNATURE", "message": "Invalid or missing Resend webhook signature."},
        )
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_JSON", "message": "Malformed JSON payload."}) from exc
    return process_resend_webhook_event(db, payload)


@app.post("/api/v1/auth/login")
async def auth_login(
    req: AuthLoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="auth", limit=20, window_seconds=60)
    email = req.email.strip().lower()
    account = db.query(UserAccount).filter(UserAccount.email == email).first()
    if not account or not account.is_active or not verify_password(req.password, account.password_hash):
        raise HTTPException(status_code=401, detail={"code": "INVALID_CREDENTIALS", "message": "Invalid email or password."})
    if settings.email_verification_required and not account.email_verified:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "EMAIL_NOT_VERIFIED",
                "message": "Verify your email address before signing in. You can request a fresh verification code or link.",
            },
        )

    _, raw_token = create_server_session(
        db,
        profile_id=account.profile_id,
        user_id=account.user_id,
        is_anonymous=False,
        ttl_hours=settings.session_ttl_hours,
    )
    clear_session_cookie(response, ANON_COOKIE_NAME)
    set_session_cookie(
        response,
        name=AUTH_COOKIE_NAME,
        raw_token=raw_token,
        max_age_seconds=settings.session_ttl_hours * 3600,
    )
    return {
        "authenticated": True,
        "is_anonymous": False,
        "user_id": account.user_id,
        "email": account.email,
        "display_name": account.display_name,
    }


@app.post("/api/v1/auth/logout")
async def auth_logout(request: Request, response: Response, db: Session = Depends(get_db)):
    verify_csrf_origin(request)
    from backend.app.auth.security import hash_session_token

    for cookie_name in (AUTH_COOKIE_NAME, ANON_COOKIE_NAME):
        raw = request.cookies.get(cookie_name)
        if raw:
            rec = db.query(UserSession).filter(UserSession.token_hash == hash_session_token(raw)).first()
            if rec and rec.revoked_at is None:
                rec.revoked_at = datetime.now(timezone.utc)
        clear_session_cookie(response, cookie_name)
    db.commit()
    return {"authenticated": False, "status": "logged_out"}


@app.get("/api/v1/auth/me")
async def auth_me(request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    return {
        "authenticated": actor.is_authenticated,
        "is_anonymous": actor.is_anonymous,
        "user_id": actor.user_id,
        "email": actor.email,
        "display_name": actor.display_name,
    }


def _probe_database_status(db: Session) -> dict[str, Any]:
    """Execute a lightweight connectivity check and report the actual active DB engine without leaking secrets."""
    bind = db.get_bind()
    dialect = getattr(getattr(bind, "dialect", None), "name", "unknown") or "unknown"
    url_obj = getattr(bind, "url", None)
    is_postgres = dialect.startswith("postgres")
    is_sqlite = dialect == "sqlite"
    engine_name = "postgresql" if is_postgres else ("sqlite" if is_sqlite else dialect)

    host = (getattr(url_obj, "host", None) or "").lower()
    is_remote_pg = is_postgres and host not in {"", "localhost", "127.0.0.1", "postgres", "db"}
    if is_remote_pg:
        label = "PostgreSQL (Neon / Managed)" if "neon" in host else "PostgreSQL (Managed)"
        location = "Managed PostgreSQL (TLS)"
    elif is_postgres:
        label = "PostgreSQL"
        location = "PostgreSQL"
    elif is_sqlite:
        db_name = getattr(url_obj, "database", None) or "database/codedna.db"
        if db_name == ":memory:":
            location = ":memory:"
        else:
            # Show relative-friendly path without exposing unrelated host internals
            location = "database/codedna.db" if db_name.endswith("codedna.db") else db_name.split("/")[-1]
        label = "Local SQLite"
    else:
        label = engine_name
        location = engine_name

    try:
        db.execute(text("SELECT 1"))
        return {
            "status": "ok",
            "engine": engine_name,
            "label": label,
            "location": location,
        }
    except Exception as exc:
        return {
            "status": "unavailable",
            "engine": engine_name,
            "label": label,
            "location": location,
            "error": f"Database connectivity check failed: {type(exc).__name__}",
        }


def _enrich_modal_validation_status(
    db: Session,
    val_health: dict[str, Any],
    db_status: dict[str, Any],
    *,
    include_admin_budget: bool = False,
) -> dict[str, Any]:
    """Combine cloud consumer configuration (Modal or Daytona) with live ledger/emergency-stop state."""
    provider = (settings.execution_provider or "modal").strip().lower()
    provider_label = "Daytona" if provider == "daytona" else "Modal"
    enriched = dict(val_health)
    enriched["execution_provider"] = provider
    enriched["configured_url"] = (
        f"{provider}://{settings.azure_modal_consumer_job_name or 'on-demand-consumer'}"
    )
    if db_status.get("status") != "ok":
        enriched["status"] = "unavailable"
        enriched["sandbox_ready"] = False
        enriched["error"] = f"Cannot verify {provider_label} execution readiness because the database is unavailable."
        return enriched

    if settings.qstash_enabled and not (settings.qstash_token and settings.qstash_dispatch_url):
        enriched["status"] = "not_configured"
        enriched["sandbox_ready"] = False
        enriched["error"] = "QStash dispatch is enabled, but QStash credentials or dispatch URL are incomplete."
        return enriched

    details = dict(enriched.get("details") or {})
    emergency_stop = False
    monthly_invocations = 0
    monthly_usd = 0.0
    unresolved_cleanup_failures = 0

    try:
        from database.models import ExecutionSpendLedger, SandboxCleanupFailure, WorkerRuntimeLedger

        wl = db.get(WorkerRuntimeLedger, "default")
        if wl is not None:
            emergency_stop = bool(wl.emergency_stop)
        ex = db.get(ExecutionSpendLedger, provider)
        if ex is not None:
            monthly_invocations = int(ex.monthly_invocations or 0)
            monthly_usd = float(ex.monthly_usd or 0.0)
        unresolved_cleanup_failures = (
            db.query(SandboxCleanupFailure)
            .filter(SandboxCleanupFailure.resolved.is_(False))
            .count()
        )
    except Exception:
        # Optional PAYG tables may not exist in minimal unit-test schemas; keep base config health
        pass

    details.update(
        {
            "provider": provider,
            "emergency_stop": emergency_stop,
            "monthly_invocations": monthly_invocations,
            "unresolved_cleanup_failures": unresolved_cleanup_failures,
        }
    )
    if include_admin_budget:
        cap_env = (
            os.getenv("CODEDNA_DAYTONA_MAX_MONTHLY_USD", "20.00")
            if provider == "daytona"
            else os.getenv("CODEDNA_MODAL_MAX_MONTHLY_USD", "0.50")
        )
        cap_usd = float(cap_env)
        remaining_usd = max(0.0, round(cap_usd - monthly_usd, 6))
        ratio = (monthly_usd / cap_usd) if cap_usd > 0 else 1.0
        warning_level = (
            "cap_reached_100pct"
            if ratio >= 1.0
            else "critical_95pct"
            if ratio >= 0.95
            else "high_90pct"
            if ratio >= 0.90
            else "elevated_75pct"
            if ratio >= 0.75
            else "notice_50pct"
            if ratio >= 0.50
            else "normal"
        )
        details["admin_budget"] = {
            "monthly_cap_usd": round(cap_usd, 4),
            "consumed_usd": round(monthly_usd, 6),
            "remaining_usd": remaining_usd,
            "utilization_pct": round(ratio * 100.0, 2),
            "warning_level": warning_level,
            "active_reservations_usd": 0.0,
            "cleanup_status": "clean" if unresolved_cleanup_failures == 0 else "degraded",
        }
    enriched["details"] = details
    enriched["emergency_stop"] = emergency_stop

    if enriched.get("status") == "ok":
        if emergency_stop:
            enriched["status"] = "paused"
            enriched["sandbox_ready"] = False
            enriched["error"] = "Worker emergency stop is active; new validation jobs are paused."
        elif unresolved_cleanup_failures > 0:
            enriched["status"] = "degraded"
            enriched["sandbox_ready"] = True
            enriched["error"] = f"{unresolved_cleanup_failures} unresolved {provider_label} sandbox cleanup failure(s) recorded."

    return enriched


@app.get("/api/v1/services/status", dependencies=[Depends(require_verified_user)])
async def services_status(request: Request, db: Session = Depends(get_db)):
    import hmac

    ai_adapter, validation_adapter = _get_adapters()
    db_status = _probe_database_status(db)
    ai_health = await ai_adapter.health()
    val_health = await validation_adapter.health()

    reconciler_hdr = (request.headers.get("X-Reconciler-Token") or "").strip()
    is_admin_caller = bool(
        settings.worker_reconciler_token
        and reconciler_hdr
        and hmac.compare_digest(reconciler_hdr, settings.worker_reconciler_token)
    )

    if not settings.use_mock_validation and is_remote_execution_provider(settings.execution_provider):
        val_payload = _enrich_modal_validation_status(
            db,
            val_health,
            db_status,
            include_admin_budget=is_admin_caller,
        )
    else:
        val_payload = {**val_health, "configured_url": settings.validation_engine_url}

    env_name = settings.sentry_environment.strip().lower() if settings.sentry_environment else ""
    if env_name not in {"local", "development", "staging", "production"}:
        env_name = "production" if settings.cookie_secure else "local"

    from backend.app.email.resend_service import get_email_provider_status

    email_status = get_email_provider_status(db, cfg=settings)
    return {
        "backend": {
            "status": "ok",
            "mode": "live",
            "environment": env_name,
            "execution_provider": settings.execution_provider,
            "payg_mode": settings.payg_mode,
            "qstash_enabled": settings.qstash_enabled,
        },
        "ai_service": {**ai_health, "configured_url": settings.ai_service_url},
        "validation_engine": val_payload,
        "database": db_status,
        "email_delivery": email_status,
        "observability": {
            "provider": "sentry",
            "status": "configured" if bool(settings.sentry_dsn.strip()) else "not_configured",
            "environment": env_name,
            "release": settings.sentry_release or SCHEMA_VERSION,
            "note": "DSN configuration only; does not assert live Sentry ingest reachability.",
        },
        "config": {
            "use_mock_ai": settings.use_mock_ai,
            "use_mock_validation": settings.use_mock_validation,
            "service_timeout_seconds": settings.service_timeout_seconds,
            "max_source_bytes": settings.max_source_bytes,
            "execution_provider": settings.execution_provider,
            "payg_mode": settings.payg_mode,
            "qstash_enabled": settings.qstash_enabled,
        },
    }


@app.get("/api/v1/capabilities", dependencies=[Depends(require_verified_user)])
async def capabilities(_actor=Depends(require_verified_user)):
    return {
        "schema_version": SCHEMA_VERSION,
        "supported_languages": ["cpp17"],
        "max_source_bytes": settings.max_source_bytes,
        "test_count_range": {"min": 5, "max": MAX_TEST_COUNT, "default": 20},
        "mutant_count_range": {"min": 1, "max": MAX_MUTANT_COUNT},
        "modes": ["programmer", "problem_setter"],
        "export_formats": ["json", "txt", "md"],
        "supports_real_cancellation": False,
        "note": "Live execution requires Raunak's validation-engine; mock mode is clearly labeled as simulated.",
    }


@app.get("/api/v1/problems", dependencies=[Depends(require_verified_user)])
async def list_problems(_actor=Depends(require_verified_user), db: Session = Depends(get_db)):
    rows = db.query(Problem).order_by(Problem.is_curated.desc(), Problem.title.asc()).all()
    return [_serialize_problem(p) for p in rows]


@app.get("/api/v1/problems/{problem_id}", dependencies=[Depends(require_verified_user)])
async def get_problem(problem_id: str, _actor=Depends(require_verified_user), db: Session = Depends(get_db)):
    problem = db.get(Problem, problem_id)
    if not problem:
        raise HTTPException(status_code=404, detail={"code": "PROBLEM_NOT_FOUND", "message": f"Problem '{problem_id}' not found."})
    return _serialize_problem(problem)


@app.post("/api/v1/problems", status_code=201, dependencies=[Depends(require_verified_user)])
async def create_problem(
    req: ProblemCreateRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="auth", limit=20, window_seconds=60)
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    if not actor.is_authenticated:
        raise HTTPException(
            status_code=401,
            detail={"code": "AUTHENTICATION_REQUIRED", "message": "Sign in to create custom problems."},
        )
    if db.get(Problem, req.problem_id):
        raise HTTPException(status_code=409, detail={"code": "PROBLEM_EXISTS", "message": f"Problem '{req.problem_id}' already exists."})
    if len(req.reference_solution.encode("utf-8")) > settings.max_source_bytes:
        raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": "Reference solution exceeds max allowed size."})
    if req.flawed_candidate and len(req.flawed_candidate.encode("utf-8")) > settings.max_source_bytes:
        raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": "Flawed candidate exceeds max allowed size."})

    problem = Problem(
        problem_id=req.problem_id,
        title=req.title,
        difficulty=req.difficulty,
        category=req.category,
        statement=req.statement,
        input_format=req.input_format,
        output_format=req.output_format,
        constraints=req.constraints,
        formal_schema=req.formal_schema,
        sample_cases=[s.model_dump() for s in req.sample_cases],
        default_strategies=[
            {
                "strategy_id": "boundary-extrema",
                "name": "Boundary Extrema",
                "description": "Test minimum and maximum stated constraints.",
                "priority": 1,
                "target_category": "missing_edge_cases",
            }
        ],
        hints=req.hints,
        reference_solution=req.reference_solution,
        flawed_candidate=req.flawed_candidate,
        known_counterexamples=[],
        extra_mutants=[],
        supported_languages=["cpp17"],
        is_curated=False,
    )
    db.add(problem)
    db.commit()
    db.refresh(problem)
    return _serialize_problem(problem)


@app.post("/api/v1/validation/sessions", status_code=201, dependencies=[Depends(require_verified_user)])
async def create_validation_session(
    req: ValidationSessionRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="execution", limit=30, window_seconds=60)
    if len(req.source_code.encode("utf-8")) > settings.max_source_bytes:
        raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": "Source code exceeds configured size limit."})
    problem = db.get(Problem, req.problem_id)
    if not problem:
        raise HTTPException(status_code=404, detail={"code": "PROBLEM_NOT_FOUND", "message": f"Problem '{req.problem_id}' not found."})

    actor = resolve_actor(request, response, db)
    reserve_persistent_quota(db, bucket="daily_global_validation", scope_key="global", limit=settings.max_daily_validations)
    reserve_persistent_quota(db, bucket="daily_user_validation", scope_key=actor.profile_id, limit=settings.max_user_daily_validations)
    if actor.is_anonymous:
        reserve_persistent_quota(
            db,
            bucket="daily_anon_ip_validation",
            scope_key=resolve_client_ip(request),
            limit=settings.max_anon_ip_daily_validations,
        )
    if req.parent_submission_id:
        parent_sub = db.get(SubmissionRecord, req.parent_submission_id)
        if not parent_sub or parent_sub.profile_id != actor.profile_id or parent_sub.problem_id != problem.problem_id:
            raise HTTPException(
                status_code=404,
                detail={"code": "PARENT_SUBMISSION_NOT_FOUND", "message": "Referenced parent submission not found."},
            )
    ai_adapter, validation_adapter = _get_adapters()
    session = await run_programmer_validation(
        db=db,
        problem=problem,
        req=req,
        ai_adapter=ai_adapter,
        validation_adapter=validation_adapter,
        parent_submission_id=req.parent_submission_id,
        profile_id=actor.profile_id,
    )
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/validation/sessions/{session_id}", dependencies=[Depends(require_verified_user)])
async def get_validation_session(session_id: str, request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    session = db.get(ValidationSession, session_id)
    if not session or session.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND", "message": f"Session '{session_id}' not found."})
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/validation/sessions/{session_id}/results", dependencies=[Depends(require_verified_user)])
async def get_validation_results(session_id: str, request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    session = db.get(ValidationSession, session_id)
    if not session or session.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND", "message": f"Session '{session_id}' not found."})
    data = _serialize_session(db, session, include_details=True)
    return {
        "session_id": session_id,
        "verdict": data["verdict"],
        "is_simulated": data["is_simulated"],
        "summary_metrics": data["summary_metrics"],
        "results": data.get("results", []),
    }


@app.get("/api/v1/validation/sessions/{session_id}/hints", dependencies=[Depends(require_verified_user)])
async def get_validation_hints(session_id: str, request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    session = db.get(ValidationSession, session_id)
    if not session or session.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND", "message": f"Session '{session_id}' not found."})
    explanation = session.explanation or {}
    return {
        "session_id": session_id,
        "hints": explanation.get("progressive_hints", []),
        "is_simulated": session.is_simulated,
    }


@app.post("/api/v1/validation/sessions/{session_id}/revalidate", status_code=201, dependencies=[Depends(require_verified_user)])
async def revalidate_session(
    session_id: str,
    req: RevalidateRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="execution", limit=30, window_seconds=60)
    if len(req.source_code.encode("utf-8")) > settings.max_source_bytes:
        raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": "Source code exceeds configured size limit."})
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    prev = db.get(ValidationSession, session_id)
    if not prev or prev.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND", "message": f"Session '{session_id}' not found."})
    problem = db.get(Problem, prev.problem_id)
    if not problem:
        raise HTTPException(status_code=404, detail={"code": "PROBLEM_NOT_FOUND", "message": "Associated problem not found."})

    # Finding #3: enforce persistent daily execution quotas on revalidation as well
    reserve_persistent_quota(db, bucket="daily_global_validation", scope_key="global", limit=settings.max_daily_validations)
    reserve_persistent_quota(db, bucket="daily_user_validation", scope_key=actor.profile_id, limit=settings.max_user_daily_validations)
    if actor.is_anonymous:
        reserve_persistent_quota(
            db,
            bucket="daily_anon_ip_validation",
            scope_key=resolve_client_ip(request),
            limit=settings.max_anon_ip_daily_validations,
        )

    ai_adapter, validation_adapter = _get_adapters()
    new_session = await run_programmer_validation(
        db=db,
        problem=problem,
        req=req,
        ai_adapter=ai_adapter,
        validation_adapter=validation_adapter,
        parent_submission_id=prev.submission_id,
        profile_id=actor.profile_id,
    )
    return {
        "previous_session_id": prev.session_id,
        "previous_verdict": prev.verdict,
        "new_session": _serialize_session(db, new_session, include_details=True),
    }


@app.post("/api/v1/test-suites/evaluate", status_code=201, dependencies=[Depends(require_verified_user)])
async def evaluate_test_suite(
    req: TestSuiteEvaluateRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="execution", limit=30, window_seconds=60)
    problem = db.get(Problem, req.problem_id)
    if not problem:
        raise HTTPException(status_code=404, detail={"code": "PROBLEM_NOT_FOUND", "message": f"Problem '{req.problem_id}' not found."})
    if req.reference_solution and len(req.reference_solution.encode("utf-8")) > settings.max_source_bytes:
        raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": "Reference solution exceeds size limit."})
    for m in req.mutants:
        if len(m.source_code.encode("utf-8")) > settings.max_source_bytes:
            raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": f"Mutant '{m.name}' exceeds size limit."})

    actor = resolve_actor(request, response, db)
    reserve_persistent_quota(db, bucket="daily_global_validation", scope_key="global", limit=settings.max_daily_validations)
    reserve_persistent_quota(db, bucket="daily_user_validation", scope_key=actor.profile_id, limit=settings.max_user_daily_validations)
    if actor.is_anonymous:
        reserve_persistent_quota(
            db,
            bucket="daily_anon_ip_validation",
            scope_key=resolve_client_ip(request),
            limit=settings.max_anon_ip_daily_validations,
        )
    ai_adapter, validation_adapter = _get_adapters()
    try:
        session = await run_problem_setter_evaluation(
            db=db,
            problem=problem,
            req=req,
            ai_adapter=ai_adapter,
            validation_adapter=validation_adapter,
            profile_id=actor.profile_id,
        )
    except ServiceUnavailableError as exc:
        raise HTTPException(status_code=503, detail=exc.structured_error.model_dump()) from exc
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/test-suites/{session_id}", dependencies=[Depends(require_verified_user)])
async def get_test_suite(session_id: str, request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    session = db.get(ValidationSession, session_id)
    if not session or session.mode != "problem_setter" or session.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "TEST_SUITE_NOT_FOUND", "message": f"Problem setter session '{session_id}' not found."})
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/test-suites/{session_id}/export", dependencies=[Depends(require_verified_user)])
async def export_test_suite(
    session_id: str,
    request: Request,
    response: Response,
    format: str = Query("json", pattern=r"^(json|txt|md)$"),
    db: Session = Depends(get_db),
):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    session = db.get(ValidationSession, session_id)
    if not session or session.mode != "problem_setter" or session.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "TEST_SUITE_NOT_FOUND", "message": f"Session '{session_id}' not found."})
    data = _serialize_session(db, session, include_details=True)
    mut = data.get("mutation_report") or {}

    if format == "json":
        return PlainTextResponse(
            content=json.dumps(data, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="codedna_{session_id}.json"'},
        )
    if format == "txt":
        lines = [
            f"# CodeDNA Export — {data['problem_title']} ({session_id})",
            f"# Simulated: {data['is_simulated']}",
            "",
        ]
        for row in mut.get("matrix", []):
            lines.append(f"[{row['test_id']}] strategy={row['strategy_id']} :: {row['input_preview']}")
        return PlainTextResponse(
            content="\n".join(lines),
            media_type="text/plain",
            headers={"Content-Disposition": f'attachment; filename="codedna_{session_id}.txt"'},
        )
    # Markdown evidence report
    rate_display = (
        f"{mut['mutation_detection_rate']}%"
        if mut.get("mutation_detection_rate_available", True) and mut.get("mutation_detection_rate") is not None
        else "N/A (inconclusive)"
    )
    md = [
        f"# CodeDNA Evidence Report — {data['problem_title']}",
        "",
        f"- **Session ID:** `{session_id}`",
        f"- **Data Source:** `{data['data_source']}` ({'SIMULATED' if data['is_simulated'] else 'LIVE EXECUTION'})",
        f"- **Complete:** `{mut.get('complete', True)}` (Inconclusive mutants: {mut.get('inconclusive_mutants', 0)})",
        f"- **Mutation Detection Rate:** {rate_display}",
        f"- **Detected / Executable Mutants:** {mut.get('detected_mutants', 0)} / {mut.get('executable_mutants', 0)}",
        f"- **Compilation-Invalid Mutants:** {mut.get('compilation_invalid_mutants', 0)}",
        "",
        "## Mutants",
        "",
        "| Mutant | Category | Status | Detected By |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for m in mut.get("mutants", []):
        by = ", ".join(m.get("detected_by_test_ids") or []) or "—"
        md.append(f"| {m['name']} | `{m['category']}` | {m['status']} | {by} |")
    return PlainTextResponse(
        content="\n".join(md),
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="codedna_{session_id}.md"'},
    )


@app.get("/api/v1/mistakes", dependencies=[Depends(require_verified_user)])
async def list_mistakes(
    request: Request,
    response: Response,
    category: str | None = None,
    correction_status: str | None = None,
    include_simulated: bool = Query(True),
    db: Session = Depends(get_db),
):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    q = db.query(MistakeEntity).filter(MistakeEntity.profile_id == actor.profile_id)
    if not include_simulated:
        q = q.filter(MistakeEntity.is_simulated.is_(False))
    if category:
        q = q.filter(MistakeEntity.category == category)
    if correction_status:
        q = q.filter(MistakeEntity.correction_status == correction_status)
    rows = q.order_by(desc(MistakeEntity.last_observed_at)).all()
    return [_serialize_mistake(m) for m in rows]


@app.get("/api/v1/mistakes/summary", dependencies=[Depends(require_verified_user)])
async def mistakes_summary(request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    rows = db.query(MistakeEntity).filter(MistakeEntity.profile_id == actor.profile_id).all()
    by_category: dict[str, int] = {}
    resolved = 0
    for m in rows:
        by_category[m.category] = by_category.get(m.category, 0) + m.recurrence_count
        if m.correction_status == "resolved":
            resolved += 1
    return {
        "total_unique_mistakes": len(rows),
        "total_occurrences": sum(m.recurrence_count for m in rows),
        "resolved_count": resolved,
        "by_category": [
            {"category": k, "count": v}
            for k, v in sorted(by_category.items(), key=lambda x: x[1], reverse=True)
        ],
    }


@app.get("/api/v1/mistakes/{mistake_id}", dependencies=[Depends(require_verified_user)])
async def get_mistake(mistake_id: str, request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    row = db.get(MistakeEntity, mistake_id)
    if not row or row.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "MISTAKE_NOT_FOUND", "message": f"Mistake '{mistake_id}' not found."})
    return _serialize_mistake(row)


@app.patch("/api/v1/mistakes/{mistake_id}", dependencies=[Depends(require_verified_user)])
async def update_mistake(
    mistake_id: str,
    req: MistakeUpdateRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    row = db.get(MistakeEntity, mistake_id)
    if not row or row.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "MISTAKE_NOT_FOUND", "message": f"Mistake '{mistake_id}' not found."})
    if req.category is not None:
        row.category = req.category
    if req.classification_status is not None:
        row.classification_status = req.classification_status.value
    if req.correction_status is not None:
        row.correction_status = req.correction_status.value
    db.commit()
    db.refresh(row)
    return _serialize_mistake(row)


@app.get("/api/v1/history", dependencies=[Depends(require_verified_user)])
async def list_history(
    request: Request,
    response: Response,
    mode: str | None = None,
    problem_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=10000),
    db: Session = Depends(get_db),
):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    q = db.query(ValidationSession).filter(ValidationSession.profile_id == actor.profile_id)
    if mode:
        q = q.filter(ValidationSession.mode == mode)
    if problem_id:
        q = q.filter(ValidationSession.problem_id == problem_id)
    rows = q.order_by(desc(ValidationSession.started_at)).offset(offset).limit(limit).all()
    return [_serialize_session(db, s, include_details=False) for s in rows]


@app.get("/api/v1/dashboard/summary", dependencies=[Depends(require_verified_user)])
async def dashboard_summary(request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    sessions = (
        db.query(ValidationSession)
        .filter(ValidationSession.profile_id == actor.profile_id)
        .order_by(desc(ValidationSession.started_at))
        .all()
    )
    session_ids = [s.session_id for s in sessions]
    mistakes = db.query(MistakeEntity).filter(MistakeEntity.profile_id == actor.profile_id).all()
    mutation_reports = (
        db.query(MutationReportRecord).filter(MutationReportRecord.session_id.in_(session_ids)).all()
        if session_ids
        else []
    )

    total_sessions = len(sessions)
    verified_failures = sum(
        1 for s in sessions if s.mode == "programmer" and s.verdict == "verified_failure_found"
    )
    verified_failures_real = sum(
        1
        for s in sessions
        if s.mode == "programmer" and s.verdict == "verified_failure_found" and not s.is_simulated
    )
    simulated_failures = verified_failures - verified_failures_real
    total_tests_executed = sum(int((s.summary_metrics or {}).get("tests_executed", 0)) for s in sessions)
    resolved_counterexamples = sum(1 for m in mistakes if m.correction_status == "resolved")
    real_mistake_count = sum(1 for m in mistakes if not m.is_simulated)
    simulated_mistake_count = sum(1 for m in mistakes if m.is_simulated)

    by_category: dict[str, int] = {}
    for m in mistakes:
        by_category[m.category] = by_category.get(m.category, 0) + m.recurrence_count

    scored_rates = [
        r.mutation_detection_rate
        for r in mutation_reports
        if r.mutation_detection_rate is not None and r.mutation_detection_rate_available
    ]
    avg_mutation_rate = (
        round(sum(scored_rates) / len(scored_rates), 1)
        if scored_rates
        else None
    )

    recent_counterexamples = [
        {
            "mistake_id": m.mistake_id,
            "session_id": m.last_session_id,
            "problem_id": m.problem_id,
            "category": m.category,
            "counterexample_input": m.counterexample_input,
            "verified_behavior": m.verified_behavior,
            "correction_status": m.correction_status,
            "is_simulated": m.is_simulated,
        }
        for m in sorted(mistakes, key=lambda x: x.last_observed_at, reverse=True)[:5]
    ]

    return {
        "total_sessions": total_sessions,
        "verified_failures_discovered": verified_failures,
        "verified_failures_real": verified_failures_real,
        "simulated_failures": simulated_failures,
        "real_mistakes": real_mistake_count,
        "simulated_mistakes": simulated_mistake_count,
        "total_tests_executed": total_tests_executed,
        "resolved_counterexamples": resolved_counterexamples,
        "recurring_mistake_categories": len(by_category),
        "avg_mutation_detection_rate": avg_mutation_rate,
        "mistake_distribution": [
            {"category": k, "count": v}
            for k, v in sorted(by_category.items(), key=lambda x: x[1], reverse=True)
        ],
        "recent_sessions": [_serialize_session(db, s, include_details=False) for s in sessions[:6]],
        "recent_counterexamples": recent_counterexamples,
    }


# ---------------------------------------------------------------------------
# Event-Driven Pay-As-You-Go Asynchronous Validation Queue & Pull Worker API
# ---------------------------------------------------------------------------
import hmac as _hmac
from backend.app.orchestration.job_queue import (
    QueueBackpressureError,
    TERMINAL_JOB_STATES,
    cancel_job,
    claim_next_job,
    commit_job_finalization,
    complete_job,
    enqueue_validation_job,
    find_stale_finalizing_jobs,
    heartbeat_job,
    record_finalization_failure,
    recover_expired_leases,
    serialize_job,
    stage_job_completion,
)
from backend.app.orchestration.modal_dispatcher import (
    ModalConsumerUnavailableError,
    build_modal_consumer_trigger,
)
from backend.app.orchestration.worker_controller import (
    BudgetExhaustedError,
    WorkerLifecycleController,
)
from backend.app.orchestration.workflow import (
    finalize_problem_setter_async_job,
    finalize_programmer_async_job,
    prepare_problem_setter_async_job,
    prepare_programmer_async_job,
)
from database.models import AsyncValidationJob

worker_controller = WorkerLifecycleController(cfg=settings)


def _get_worker_controller() -> WorkerLifecycleController:
    return getattr(app.state, "worker_controller", None) or worker_controller


def _get_qstash_dispatcher():
    from backend.app.orchestration.qstash_dispatcher import QStashDispatcher

    return getattr(app.state, "qstash_dispatcher", None) or QStashDispatcher(
        token=settings.qstash_token,
        publish_lease_seconds=settings.qstash_publish_lease_seconds,
    )


def _get_modal_consumer_trigger():
    return getattr(app.state, "modal_consumer_trigger", None) or build_modal_consumer_trigger(settings)


def _validate_engine_report_payload(mode: str, engine_report: Any) -> None:
    """Validate raw worker report against authoritative product schemas before staging (H4)."""
    if engine_report is None:
        return
    from backend.app.schemas.contracts import MutationReport, ValidationReport

    if mode == "problem_setter":
        MutationReport.model_validate(engine_report)
    else:
        ValidationReport.model_validate(engine_report)


async def _run_product_finalization(
    db: Session,
    *,
    job: AsyncValidationJob,
    engine_report: dict | None,
    engine_error: dict | None,
) -> None:
    """Execute idempotent product finalizers (TestResults, Explanations, Hints, Mistake Memory, MutationReport)."""
    workflow_meta = (job.payload or {}).get("workflow_meta") or {}
    if not job.session_id or (engine_report is None and engine_error is None):
        return
    problem = db.get(Problem, job.problem_id)
    if job.mode == "programmer" and problem is not None:
        ai_adapter, _ = _get_adapters()
        await finalize_programmer_async_job(
            db,
            session_id=job.session_id,
            problem=problem,
            raw_engine_report=engine_report,
            ai_adapter=ai_adapter,
            workflow_meta=workflow_meta,
            engine_error=engine_error,
        )
    elif job.mode == "problem_setter":
        await finalize_problem_setter_async_job(
            db,
            session_id=job.session_id,
            raw_mutation_report=engine_report,
            workflow_meta=workflow_meta,
            engine_error=engine_error,
        )


def _require_worker_auth(request: Request, *, allow_reconciler: bool = False) -> None:
    expected_worker = settings.worker_shared_secret.strip()
    expected_reconciler = (settings.worker_reconciler_token or expected_worker).strip()
    if not expected_worker and not (allow_reconciler and expected_reconciler):
        raise HTTPException(
            status_code=503,
            detail={"code": "WORKER_AUTH_UNCONFIGURED", "message": "Worker shared secret is not configured."},
        )
    supplied_worker = (request.headers.get("x-worker-token") or "").strip()
    supplied_reconciler = (request.headers.get("x-reconciler-token") or "").strip()

    ok = False
    if expected_worker and supplied_worker and _hmac.compare_digest(supplied_worker, expected_worker):
        ok = True
    if allow_reconciler and expected_reconciler and supplied_reconciler and _hmac.compare_digest(supplied_reconciler, expected_reconciler):
        ok = True
    if not ok:
        raise HTTPException(
            status_code=401,
            detail={"code": "INVALID_WORKER_TOKEN", "message": "Invalid worker authentication token."},
        )


def _serialize_job_with_session(db: Session, job: AsyncValidationJob) -> dict:
    data = serialize_job(job)
    if job.session_id and job.status in TERMINAL_JOB_STATES:
        session = db.get(ValidationSession, job.session_id)
        if session is not None:
            data["session"] = _serialize_session(db, session, include_details=True)
    return data


@app.post("/api/v1/jobs/validation", status_code=202, dependencies=[Depends(require_verified_user)])
async def submit_async_validation_job(
    req: ValidationSessionRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="execution", limit=30, window_seconds=60)
    if len(req.source_code.encode("utf-8")) > settings.max_source_bytes:
        raise HTTPException(
            status_code=413,
            detail={"code": "SOURCE_TOO_LARGE", "message": "Source code exceeds configured size limit."},
        )
    problem = db.get(Problem, req.problem_id)
    if not problem:
        raise HTTPException(
            status_code=404,
            detail={"code": "PROBLEM_NOT_FOUND", "message": f"Problem '{req.problem_id}' not found."},
        )

    actor = resolve_actor(request, response, db, create_anon_if_missing=True)
    idem_key = (request.headers.get("idempotency-key") or "").strip()[:128] or None

    # Deduplicate before consuming quota so retries with the same Idempotency-Key do not double-charge
    if idem_key:
        existing = (
            db.query(AsyncValidationJob)
            .filter(
                AsyncValidationJob.profile_id == actor.profile_id,
                AsyncValidationJob.idempotency_key == idem_key,
            )
            .first()
        )
        if existing is not None:
            return _serialize_job_with_session(db, existing)

    ctrl = _get_worker_controller()
    # Fail-closed budget check BEFORE creating sessions or spending AI calls
    try:
        ctrl.check_admission_budget(db)
    except BudgetExhaustedError as exc:
        raise HTTPException(status_code=503, detail={"code": "WORKER_BUDGET_EXHAUSTED", "message": str(exc)}) from exc

    reserve_persistent_quota(db, bucket="daily_global_validation", scope_key="global", limit=settings.max_daily_validations)
    reserve_persistent_quota(db, bucket="daily_user_validation", scope_key=actor.profile_id, limit=settings.max_user_daily_validations)
    if actor.is_anonymous:
        reserve_persistent_quota(
            db,
            bucket="daily_anon_ip_validation",
            scope_key=resolve_client_ip(request),
            limit=settings.max_anon_ip_daily_validations,
        )

    # Preserve complete CodeDNA workflow: AI analysis, Mistake Memory, formal constraints, SubmissionRecord & ValidationSession
    ai_adapter, _ = _get_adapters()
    session, worker_payload = await prepare_programmer_async_job(
        db,
        problem,
        req,
        ai_adapter,
        profile_id=actor.profile_id,
    )

    try:
        job, _ = enqueue_validation_job(
            db,
            profile_id=actor.profile_id,
            problem_id=req.problem_id,
            mode="programmer",
            payload=worker_payload,
            controller=ctrl,
            idempotency_key=idem_key,
            session_id=session.session_id,
            cfg=settings,
            qstash_dispatcher=_get_qstash_dispatcher() if settings.qstash_enabled else None,
            modal_trigger=_get_modal_consumer_trigger() if requires_consumer_dispatch(settings.execution_provider) else None,
        )
    except QueueBackpressureError as exc:
        raise HTTPException(status_code=429, detail={"code": "QUEUE_AT_CAPACITY", "message": str(exc)}) from exc
    except BudgetExhaustedError as exc:
        raise HTTPException(status_code=503, detail={"code": "WORKER_BUDGET_EXHAUSTED", "message": str(exc)}) from exc
    except ModalConsumerUnavailableError as exc:
        raise HTTPException(status_code=503, detail={"code": "MODAL_CONSUMER_UNCONFIGURED", "message": str(exc)}) from exc

    return _serialize_job_with_session(db, job)


@app.post("/api/v1/jobs/test-suites", status_code=202, dependencies=[Depends(require_verified_user)])
async def submit_async_test_suite_job(
    req: TestSuiteEvaluateRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="execution", limit=30, window_seconds=60)
    problem = db.get(Problem, req.problem_id)
    if not problem:
        raise HTTPException(
            status_code=404,
            detail={"code": "PROBLEM_NOT_FOUND", "message": f"Problem '{req.problem_id}' not found."},
        )

    actor = resolve_actor(request, response, db, create_anon_if_missing=True)
    idem_key = (request.headers.get("idempotency-key") or "").strip()[:128] or None
    if idem_key:
        existing = (
            db.query(AsyncValidationJob)
            .filter(
                AsyncValidationJob.profile_id == actor.profile_id,
                AsyncValidationJob.idempotency_key == idem_key,
            )
            .first()
        )
        if existing is not None:
            return _serialize_job_with_session(db, existing)

    ctrl = _get_worker_controller()
    try:
        ctrl.check_admission_budget(db)
    except BudgetExhaustedError as exc:
        raise HTTPException(status_code=503, detail={"code": "WORKER_BUDGET_EXHAUSTED", "message": str(exc)}) from exc

    reserve_persistent_quota(db, bucket="daily_global_validation", scope_key="global", limit=settings.max_daily_validations)
    reserve_persistent_quota(db, bucket="daily_user_validation", scope_key=actor.profile_id, limit=settings.max_user_daily_validations)
    if actor.is_anonymous:
        reserve_persistent_quota(
            db,
            bucket="daily_anon_ip_validation",
            scope_key=resolve_client_ip(request),
            limit=settings.max_anon_ip_daily_validations,
        )

    ai_adapter, _ = _get_adapters()
    session, worker_payload = await prepare_problem_setter_async_job(
        db,
        problem,
        req,
        ai_adapter,
        profile_id=actor.profile_id,
    )

    try:
        job, _ = enqueue_validation_job(
            db,
            profile_id=actor.profile_id,
            problem_id=req.problem_id,
            mode="problem_setter",
            payload=worker_payload,
            controller=ctrl,
            idempotency_key=idem_key,
            session_id=session.session_id,
            cfg=settings,
            qstash_dispatcher=_get_qstash_dispatcher() if settings.qstash_enabled else None,
            modal_trigger=_get_modal_consumer_trigger() if requires_consumer_dispatch(settings.execution_provider) else None,
        )
    except QueueBackpressureError as exc:
        raise HTTPException(status_code=429, detail={"code": "QUEUE_AT_CAPACITY", "message": str(exc)}) from exc
    except BudgetExhaustedError as exc:
        raise HTTPException(status_code=503, detail={"code": "WORKER_BUDGET_EXHAUSTED", "message": str(exc)}) from exc
    except ModalConsumerUnavailableError as exc:
        raise HTTPException(status_code=503, detail={"code": "MODAL_CONSUMER_UNCONFIGURED", "message": str(exc)}) from exc

    return _serialize_job_with_session(db, job)


@app.get("/api/v1/jobs/{job_id}", dependencies=[Depends(require_verified_user)])
async def get_async_job_status(
    job_id: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    ctrl = _get_worker_controller()
    recover_expired_leases(db, controller=ctrl)
    job = db.get(AsyncValidationJob, job_id)
    if not job or job.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "JOB_NOT_FOUND", "message": f"Job '{job_id}' not found."})
    return _serialize_job_with_session(db, job)


@app.post("/api/v1/jobs/{job_id}/cancel", dependencies=[Depends(require_verified_user)])
async def cancel_async_job(
    job_id: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    verify_csrf_origin(request)
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    ctrl = _get_worker_controller()
    job = cancel_job(db, job_id=job_id, profile_id=actor.profile_id, controller=ctrl)
    if not job:
        raise HTTPException(status_code=404, detail={"code": "JOB_NOT_FOUND", "message": f"Job '{job_id}' not found."})
    return _serialize_job_with_session(db, job)


@app.post("/api/v1/internal/worker/claim")
async def worker_claim_job(request: Request, db: Session = Depends(get_db)):
    _require_worker_auth(request)
    body = await request.json() if await request.body() else {}
    worker_id = str(body.get("worker_id") or "worker-1")[:128]
    ctrl = _get_worker_controller()
    job = claim_next_job(db, worker_id=worker_id, controller=ctrl, cfg=settings)
    if job is None:
        return {"job": None}
    return {
        "job": {
            **serialize_job(job, include_lease_token=True),
            "payload": job.payload,
            "lease_seconds": settings.async_job_lease_seconds,
        }
    }


@app.post("/api/v1/internal/worker/heartbeat/{job_id}")
async def worker_heartbeat_job(job_id: str, request: Request, db: Session = Depends(get_db)):
    _require_worker_auth(request)
    body = await request.json() if await request.body() else {}
    worker_id = str(body.get("worker_id") or "")[:128]
    lease_token = body.get("lease_token")
    job = heartbeat_job(db, job_id=job_id, worker_id=worker_id, lease_token=lease_token, cfg=settings)
    if job is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "LEASE_LOST", "message": "Job is not actively leased by this worker/fencing token."},
        )
    return serialize_job(job)


@app.post("/api/v1/internal/worker/complete/{job_id}")
async def worker_complete_job(job_id: str, request: Request, db: Session = Depends(get_db)):
    _require_worker_auth(request)
    body = await request.json() if await request.body() else {}
    worker_id = str(body.get("worker_id") or "")[:128]
    lease_token = body.get("lease_token")
    final_status = str(body.get("status") or "completed")
    engine_report = body.get("engine_report")
    engine_error = body.get("error")
    elapsed_seconds = int(body.get("elapsed_seconds") or 0)
    ctrl = _get_worker_controller()

    existing = db.get(AsyncValidationJob, job_id)
    if existing is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "LEASE_LOST", "message": "Job is not actively leased by this worker/fencing token."},
        )

    # Validate engine report schema BEFORE staging or touching lease state (H4)
    if engine_report is not None:
        try:
            _validate_engine_report_payload(existing.mode, engine_report)
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail={"code": "INVALID_ENGINE_REPORT", "message": f"Malformed engine report: {exc}"},
            ) from exc

    # Phase 1: durably persist raw report and enter `finalizing` (keeps lease active until finalization commits)
    try:
        staged = stage_job_completion(
            db,
            job_id=job_id,
            worker_id=worker_id,
            lease_token=lease_token,
            final_status=final_status,
            session_id=body.get("session_id"),
            engine_report=engine_report,
            result_summary=body.get("result_summary"),
            error=engine_error,
            cfg=settings,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_STATUS", "message": str(exc)}) from exc
    if staged is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "LEASE_LOST", "message": "Job is not actively leased by this worker/fencing token."},
        )

    # Phase 2: execute durable, idempotent product finalization BEFORE marking job terminal
    try:
        await _run_product_finalization(
            db,
            job=staged,
            engine_report=staged.raw_engine_report,
            engine_error=staged.error,
        )
    except Exception as exc:
        db.rollback()
        record_finalization_failure(db, job_id=job_id, error_message=str(exc))
        raise HTTPException(
            status_code=503,
            detail={
                "code": "FINALIZATION_INCOMPLETE",
                "message": f"Product finalization failed; job retained in finalizing state for retry: {exc}",
            },
        ) from exc

    # Phase 3: atomically transition `finalizing` -> terminal status and release capacity/lease
    finalized = commit_job_finalization(
        db,
        job_id=job_id,
        controller=ctrl,
        worker_id=worker_id,
        lease_token=lease_token,
        elapsed_seconds=elapsed_seconds,
    )
    if finalized is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "LEASE_LOST", "message": "Job lease changed before finalization commit."},
        )

    return _serialize_job_with_session(db, finalized)


@app.post("/api/v1/internal/worker/reconcile")
async def worker_reconcile(request: Request, db: Session = Depends(get_db)):
    """Event-driven reconciliation endpoint called by Azure Container Apps Scheduled Job.

    Recovers expired leases, completes interrupted `finalizing` jobs (H4), flushes pending
    and stale publishing outbox rows (H3), syncs actual VM power state, and re-triggers
    the Modal consumer when queued jobs remain in Modal mode (without starting an Azure VM).
    """
    _require_worker_auth(request, allow_reconciler=True)
    ctrl = _get_worker_controller()
    recovered = recover_expired_leases(db, controller=ctrl)

    # Recover any jobs that crashed after staging raw reports but before committing finalization (H4)
    finalizations_recovered: list[str] = []
    for stale_job in find_stale_finalizing_jobs(db):
        try:
            await _run_product_finalization(
                db,
                job=stale_job,
                engine_report=stale_job.raw_engine_report,
                engine_error=stale_job.error,
            )
            done = commit_job_finalization(
                db,
                job_id=stale_job.job_id,
                controller=ctrl,
                allow_reconciler_override=True,
            )
            if done is not None:
                finalizations_recovered.append(done.job_id)
        except Exception as exc:
            db.rollback()
            record_finalization_failure(db, job_id=stale_job.job_id, error_message=str(exc))

    outbox_flush = None
    if settings.qstash_enabled:
        outbox_flush = _get_qstash_dispatcher().flush_pending_outbox(db, controller=ctrl)

    modal_retriggered = False
    if requires_consumer_dispatch(settings.execution_provider):
        queued_modal = db.query(AsyncValidationJob).filter(AsyncValidationJob.status == "queued").first()
        if queued_modal is not None:
            try:
                _get_modal_consumer_trigger().trigger_consumer(job_id=queued_modal.job_id)
                modal_retriggered = True
            except ModalConsumerUnavailableError:
                modal_retriggered = False

    reconcile_result = ctrl.reconcile(db)
    auth_retention = None
    try:
        from backend.app.email.resend_service import cleanup_expired_auth_records

        auth_retention = cleanup_expired_auth_records(
            db, retention_days=settings.email_retention_days
        )
    except Exception as exc:
        db.rollback()
        auth_retention = {"error": type(exc).__name__}

    bind = db.get_bind()
    # Release request pooled DB connection BEFORE spawning worker-thread flush session
    db.close()

    email_outbox_flush = None
    if settings.resend_api_key.strip() and settings.resend_from_email.strip():
        from backend.app.email.resend_service import flush_email_outbox_nonblocking

        try:
            email_outbox_flush = await flush_email_outbox_nonblocking(
                bind=bind, limit=20, cfg=settings
            )
        except Exception as exc:
            email_outbox_flush = {"error": type(exc).__name__}

    return {
        "recovered_jobs": recovered,
        "finalizations_recovered": finalizations_recovered,
        "outbox_flush": outbox_flush,
        "email_outbox_flush": email_outbox_flush,
        "auth_retention": auth_retention,
        "modal_retriggered": modal_retriggered,
        **reconcile_result,
    }


@app.post("/api/v1/internal/qstash/email-retry", status_code=202)
async def qstash_email_retry_webhook(request: Request, db: Session = Depends(get_db)):
    """Event-driven delayed QStash email retry receiver (opaque delivery_id only).

    Verifies QStash HS256 JWT signature + destination binding, then attempts one
    non-blocking delivery off the event loop (refusing expired or purged rows).
    """
    from backend.app.email.resend_service import (
        _resolve_qstash_email_retry_url,
        dispatch_delivery_nonblocking,
    )
    from backend.app.orchestration.qstash_dispatcher import (
        QStashSignatureError,
        verify_qstash_signature,
    )

    if not settings.qstash_enabled:
        raise HTTPException(
            status_code=503,
            detail={"code": "QSTASH_DISABLED", "message": "QStash dispatch is not enabled on this backend."},
        )
    raw_body = await request.body()
    sig_header = request.headers.get("Upstash-Signature", "")
    expected_url = _resolve_qstash_email_retry_url(settings)
    if not expected_url:
        raise HTTPException(
            status_code=503,
            detail={"code": "QSTASH_URL_UNCONFIGURED", "message": "QStash destination URL is not configured."},
        )
    try:
        verify_qstash_signature(
            signature_jwt=sig_header,
            body_bytes=raw_body,
            expected_url=expected_url,
            current_signing_key=settings.qstash_current_signing_key,
            next_signing_key=settings.qstash_next_signing_key,
        )
    except QStashSignatureError as exc:
        raise HTTPException(
            status_code=401,
            detail={"code": "INVALID_QSTASH_SIGNATURE", "message": str(exc)},
        ) from exc

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_JSON", "message": "Malformed JSON payload."}) from exc

    delivery_id = str(payload.get("delivery_id") or "").strip() if isinstance(payload, dict) else ""
    if not delivery_id:
        raise HTTPException(status_code=422, detail={"code": "MISSING_DELIVERY_ID", "message": "delivery_id is required."})

    bind = db.get_bind()
    db.close()
    ok, status = await dispatch_delivery_nonblocking(
        delivery_id,
        bind=bind,
        cfg=settings,
        allow_fast_retry=False,
        allow_qstash_retry=False,
    )
    return {"accepted": True, "delivery_id": delivery_id, "dispatched": ok, "status": status}


@app.post("/api/v1/internal/qstash/dispatch", status_code=202)
async def qstash_dispatch_webhook(request: Request, db: Session = Depends(get_db)):
    """Optional QStash push-dispatch receiver (opaque job_id only, signature + destination verified).

    Keeps long-running execution outside short QStash webhook timeouts: verifies JWT signature,
    checks PostgreSQL job state idempotently, triggers durable consumer handoff (Azure VM in
    Docker mode, or Azure Container Apps Job / consumer trigger in Modal mode), and returns
    202 Accepted ONLY after durable handoff succeeds.
    """
    from backend.app.orchestration.qstash_dispatcher import (
        QStashSignatureError,
        verify_qstash_signature,
    )

    raw_body = await request.body()
    sig = request.headers.get("upstash-signature") or ""
    expected_url = settings.qstash_dispatch_url.strip() or str(request.url)
    try:
        verify_qstash_signature(
            signature_jwt=sig,
            body_bytes=raw_body,
            expected_url=expected_url,
            current_signing_key=settings.qstash_current_signing_key,
            next_signing_key=settings.qstash_next_signing_key,
        )
    except QStashSignatureError as exc:
        raise HTTPException(
            status_code=401,
            detail={"code": "INVALID_QSTASH_SIGNATURE", "message": str(exc)},
        ) from exc

    try:
        data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_JSON", "message": "Invalid QStash webhook payload."},
        ) from exc

    job_id = str(data.get("job_id") or "").strip()
    if not job_id:
        raise HTTPException(
            status_code=422,
            detail={"code": "MISSING_JOB_ID", "message": "Opaque job_id is required."},
        )

    job = db.get(AsyncValidationJob, job_id)
    if job is None:
        return {"status": "job_not_found_ignored", "job_id": job_id}
    if job.status in TERMINAL_JOB_STATES or job.status in {"running", "finalizing"}:
        return {"status": "duplicate_ignored", "job_id": job_id, "job_status": job.status}

    if requires_consumer_dispatch(settings.execution_provider):
        try:
            trigger_res = _get_modal_consumer_trigger().trigger_consumer(job_id=job_id)
        except ModalConsumerUnavailableError as exc:
            # Fail closed: never falsely return 202 if no durable cloud consumer accepted handoff (H1)
            raise HTTPException(
                status_code=503,
                detail={"code": "MODAL_CONSUMER_UNCONFIGURED", "message": str(exc)},
            ) from exc
        return {
            "status": f"accepted_{settings.execution_provider}_provider",
            "job_id": job_id,
            "job_status": job.status,
            "execution_provider": settings.execution_provider,
            "consumer_trigger_mode": trigger_res.trigger_mode,
            "consumer_execution_id": trigger_res.execution_id,
        }

    ctrl = _get_worker_controller()
    try:
        decision = ctrl.ensure_worker_started(db, already_reserved_seconds=max(1, job.reserved_seconds))
        if decision.action == "started" and job.status == "queued":
            job.status = "starting_worker"
            db.commit()
    except Exception as exc:
        return {"status": "worker_start_deferred", "job_id": job_id, "detail": str(exc)}

    return {
        "status": "accepted",
        "job_id": job_id,
        "job_status": job.status,
        "execution_provider": "docker",
        "worker_action": decision.action,
    }


# ---------------------------------------------------------------------------
# CodeDNA V2 Platform Endpoints: Provider Catalog & Reusable Integrations
# ---------------------------------------------------------------------------


@app.get("/api/v1/providers", dependencies=[Depends(require_verified_user)])
async def list_execution_providers(_actor=Depends(require_verified_user)):
    """Return sanitized execution provider catalog, active provider, and V2 feature flags."""
    from backend.app.config.feature_flags import get_feature_flags

    flags = get_feature_flags()
    active_provider = (settings.execution_provider or "docker").strip().lower()
    daytona_enabled = os.getenv("DAYTONA_ENABLED", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    providers = [
        {
            "provider_id": "docker",
            "display_name": "Docker Sandbox (Local / VM)",
            "active": active_provider == "docker",
            "enabled": True,
            "isolation_profile": "container_hardened",
            "capabilities": {
                "supports_batch_execution": True,
                "supports_network_isolation": True,
                "supports_immutable_image_digest": True,
                "supports_persistent_cache": False,
            },
        },
        {
            "provider_id": "modal",
            "display_name": "Modal Serverless gVisor Sandbox",
            "active": active_provider == "modal",
            "enabled": active_provider == "modal" or bool(os.getenv("MODAL_TOKEN_ID", "").strip()),
            "isolation_profile": "gvisor_sandbox",
            "capabilities": {
                "supports_batch_execution": True,
                "supports_network_isolation": True,
                "supports_immutable_image_digest": True,
                "supports_persistent_cache": False,
            },
        },
        {
            "provider_id": "daytona",
            "display_name": "Daytona Sandbox (Optional Adapter)",
            "active": active_provider == "daytona",
            "enabled": daytona_enabled,
            "isolation_profile": "microvm_sandbox",
            "capabilities": {
                "supports_batch_execution": True,
                "supports_network_isolation": True,
                "supports_immutable_image_digest": True,
                "supports_persistent_cache": False,
            },
            "status_note": (
                "Enabled via DAYTONA_ENABLED"
                if daytona_enabled
                else "Foundation adapter installed; disabled by default (DAYTONA_ENABLED=false)."
            ),
        },
    ]

    return {
        "active_provider": active_provider,
        "provider_auto_select": flags.provider_auto_select,
        "feature_flags": flags.as_dict(),
        "providers": providers,
    }


@app.get("/api/v1/integrations/status", dependencies=[Depends(require_verified_user)])
async def get_integrations_status(_actor=Depends(require_verified_user)):
    """Return honest, secret-free readiness status for all registered external integrations."""
    from backend.app.integrations import (
        build_default_integration_registry,
        build_default_platform_registry,
    )

    registry = build_default_integration_registry()
    platforms = build_default_platform_registry()
    return {
        "integrations": registry.list_statuses(),
        "platforms": platforms.list_capabilities(),
    }


@app.get("/api/v1/integrations/platforms", dependencies=[Depends(require_verified_user)])
async def list_competitive_programming_platforms(_actor=Depends(require_verified_user)):
    """Return supported competitive programming platforms and their honest capabilities."""
    from backend.app.integrations import build_default_platform_registry

    platforms = build_default_platform_registry()
    return {
        "platforms": platforms.list_capabilities(),
        "statuses": platforms.list_statuses(),
    }


@app.post("/api/v1/integrations/problems/import", dependencies=[Depends(require_verified_user)])
async def import_external_problem(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Unified, idempotent external problem import (Codeforces, LeetCode, CodeChef, AtCoder, Competitive Companion)."""
    from backend.app.integrations import (
        CompetitiveCompanionValidationError,
        IntegrationError,
        normalize_platform_import_request,
        upsert_imported_problem,
    )

    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="default", limit=60, window_seconds=60)
    actor = resolve_actor(request, response, db, create_anon_if_missing=True)

    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_JSON", "message": "Request body must be valid JSON."},
        ) from exc

    if not isinstance(body, dict):
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_IMPORT_PAYLOAD", "message": "Request body must be a JSON object."},
        )

    platform = body.get("platform")
    url = body.get("url")
    inner_payload = body.get("payload") if isinstance(body.get("payload"), dict) else body

    try:
        normalized = normalize_platform_import_request(
            platform=str(platform) if platform else None,
            url=str(url) if url else None,
            payload=inner_payload,
        )
        outcome = upsert_imported_problem(db, profile_id=actor.profile_id, normalized=normalized)
    except (CompetitiveCompanionValidationError, IntegrationError) as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_IMPORT_PAYLOAD", "message": str(exc)},
        ) from exc

    return {
        "status": outcome.action,
        "import": outcome.as_dict(),
    }


@app.get("/api/v1/integrations/problems/imports", dependencies=[Depends(require_verified_user)])
async def get_imported_problems(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """List external problems imported by the current actor."""
    from backend.app.integrations import list_actor_imports

    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    return {
        "imports": list_actor_imports(db, profile_id=actor.profile_id),
    }


@app.get("/api/v1/integrations/github/status", dependencies=[Depends(require_verified_user)])
async def get_github_connection_status(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Return actor-scoped GitHub connection status (never exposes access tokens)."""
    from backend.app.integrations import GitHubReadOnlyConnector
    from database.models import ExternalIntegrationConnection

    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    connector = GitHubReadOnlyConnector()
    conn = (
        db.query(ExternalIntegrationConnection)
        .filter(
            ExternalIntegrationConnection.profile_id == actor.profile_id,
            ExternalIntegrationConnection.provider == "github",
        )
        .first()
    )
    return {
        "integration": connector.get_status().as_dict(),
        "connection": connector.sanitize_connection_record(conn) if conn else {
            "provider": "github",
            "status": "disconnected",
            "external_username": None,
            "scopes": [],
            "last_synced_at": None,
            "revoked_at": None,
            "has_token_stored": False,
        },
    }


@app.post("/api/v1/integrations/github/disconnect", dependencies=[Depends(require_verified_user)])
async def disconnect_github_integration(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Disconnect and clear stored server-side GitHub token for the current actor."""
    from database.models import ExternalIntegrationConnection, utcnow

    verify_csrf_origin(request)
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    conn = (
        db.query(ExternalIntegrationConnection)
        .filter(
            ExternalIntegrationConnection.profile_id == actor.profile_id,
            ExternalIntegrationConnection.provider == "github",
        )
        .first()
    )
    if conn is not None:
        conn.status = "revoked"
        conn.encrypted_access_token = None
        conn.revoked_at = utcnow()
        conn.updated_at = utcnow()
        db.commit()
    return {"provider": "github", "status": "disconnected"}


@app.post("/api/v1/integrations/competitive-companion/import", dependencies=[Depends(require_verified_user)])
async def import_competitive_companion_problem(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Validate, normalize, and persist a Competitive Companion JSON payload (zero scraping)."""
    from backend.app.integrations import (
        CompetitiveCompanionValidationError,
        IntegrationError,
        normalize_competitive_companion_payload,
        normalize_competitive_companion_to_external,
        upsert_imported_problem,
    )

    verify_csrf_origin(request)
    rate_limiter.check(request, bucket="default", limit=60, window_seconds=60)
    actor = resolve_actor(request, response, db, create_anon_if_missing=True)

    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_JSON", "message": "Request body must be valid JSON."},
        ) from exc

    try:
        normalized = normalize_competitive_companion_payload(payload)
        external = normalize_competitive_companion_to_external(payload)
        outcome = upsert_imported_problem(db, profile_id=actor.profile_id, normalized=external)
    except (CompetitiveCompanionValidationError, IntegrationError) as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_IMPORT_PAYLOAD", "message": str(exc)},
        ) from exc

    return {
        "status": outcome.action,
        "problem": normalized.as_dict(),
        "import": outcome.as_dict(),
    }
