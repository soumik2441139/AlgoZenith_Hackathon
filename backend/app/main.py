"""CodeDNA Main Application Backend (FastAPI)."""

from __future__ import annotations

import json
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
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
    reserve_persistent_quota,
    resolve_actor,
    resolve_client_ip,
    set_session_cookie,
    verify_csrf_origin,
    verify_password,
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

    init_sentry_if_configured(
        dsn=settings.sentry_dsn,
        environment=settings.sentry_environment,
        release=SCHEMA_VERSION,
    )
    init_db()
    yield


app = FastAPI(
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
        "use_mock_ai": settings.use_mock_ai,
        "use_mock_validation": settings.use_mock_validation,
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
        raise HTTPException(status_code=409, detail={"code": "EMAIL_ALREADY_REGISTERED", "message": "An account with this email already exists."})

    try:
        pw_hash = hash_password(req.password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_PASSWORD", "message": str(exc)}) from exc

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
    )
    db.add(account)
    db.commit()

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
        "user_id": account.user_id,
        "email": account.email,
        "display_name": account.display_name,
    }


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
) -> dict[str, Any]:
    """Combine Modal consumer configuration with live ledger/emergency-stop state from the active database."""
    enriched = dict(val_health)
    enriched["configured_url"] = (
        f"modal://{settings.azure_modal_consumer_job_name or 'on-demand-consumer'}"
    )
    if db_status.get("status") != "ok":
        enriched["status"] = "unavailable"
        enriched["sandbox_ready"] = False
        enriched["error"] = "Cannot verify Modal execution readiness because the database is unavailable."
        return enriched

    if settings.qstash_enabled and not (settings.qstash_token and settings.qstash_dispatch_url):
        enriched["status"] = "not_configured"
        enriched["sandbox_ready"] = False
        enriched["error"] = "QStash dispatch is enabled, but QStash credentials or dispatch URL are incomplete."
        return enriched

    details = dict(enriched.get("details") or {})
    emergency_stop = False
    monthly_invocations = 0
    unresolved_cleanup_failures = 0

    try:
        from database.models import ExecutionSpendLedger, SandboxCleanupFailure, WorkerRuntimeLedger

        wl = db.get(WorkerRuntimeLedger, "default")
        if wl is not None:
            emergency_stop = bool(wl.emergency_stop)
        ex = db.get(ExecutionSpendLedger, "modal")
        if ex is not None:
            monthly_invocations = int(ex.monthly_invocations or 0)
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
            "emergency_stop": emergency_stop,
            "monthly_invocations": monthly_invocations,
            "unresolved_cleanup_failures": unresolved_cleanup_failures,
        }
    )
    enriched["details"] = details
    enriched["emergency_stop"] = emergency_stop

    if enriched.get("status") == "ok":
        if emergency_stop:
            enriched["status"] = "degraded"
            enriched["sandbox_ready"] = False
            enriched["error"] = "Worker emergency stop is active; new validation jobs are paused."
        elif unresolved_cleanup_failures > 0:
            enriched["status"] = "degraded"
            enriched["sandbox_ready"] = True
            enriched["error"] = f"{unresolved_cleanup_failures} unresolved Modal sandbox cleanup failure(s) recorded."

    return enriched


@app.get("/api/v1/services/status")
async def services_status(db: Session = Depends(get_db)):
    ai_adapter, validation_adapter = _get_adapters()
    db_status = _probe_database_status(db)
    ai_health = await ai_adapter.health()
    val_health = await validation_adapter.health()

    if not settings.use_mock_validation and settings.execution_provider == "modal":
        val_payload = _enrich_modal_validation_status(db, val_health, db_status)
    else:
        val_payload = {**val_health, "configured_url": settings.validation_engine_url}

    env_name = settings.sentry_environment.strip().lower() if settings.sentry_environment else ""
    if env_name not in {"local", "development", "staging", "production"}:
        env_name = "production" if settings.cookie_secure else "local"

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


@app.get("/api/v1/capabilities")
async def capabilities():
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


@app.get("/api/v1/problems")
async def list_problems(db: Session = Depends(get_db)):
    rows = db.query(Problem).order_by(Problem.is_curated.desc(), Problem.title.asc()).all()
    return [_serialize_problem(p) for p in rows]


@app.get("/api/v1/problems/{problem_id}")
async def get_problem(problem_id: str, db: Session = Depends(get_db)):
    problem = db.get(Problem, problem_id)
    if not problem:
        raise HTTPException(status_code=404, detail={"code": "PROBLEM_NOT_FOUND", "message": f"Problem '{problem_id}' not found."})
    return _serialize_problem(problem)


@app.post("/api/v1/problems", status_code=201)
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


@app.post("/api/v1/validation/sessions", status_code=201)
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


@app.get("/api/v1/validation/sessions/{session_id}")
async def get_validation_session(session_id: str, request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    session = db.get(ValidationSession, session_id)
    if not session or session.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND", "message": f"Session '{session_id}' not found."})
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/validation/sessions/{session_id}/results")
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


@app.get("/api/v1/validation/sessions/{session_id}/hints")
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


@app.post("/api/v1/validation/sessions/{session_id}/revalidate", status_code=201)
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


@app.post("/api/v1/test-suites/evaluate", status_code=201)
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


@app.get("/api/v1/test-suites/{session_id}")
async def get_test_suite(session_id: str, request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    session = db.get(ValidationSession, session_id)
    if not session or session.mode != "problem_setter" or session.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "TEST_SUITE_NOT_FOUND", "message": f"Problem setter session '{session_id}' not found."})
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/test-suites/{session_id}/export")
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


@app.get("/api/v1/mistakes")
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


@app.get("/api/v1/mistakes/summary")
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


@app.get("/api/v1/mistakes/{mistake_id}")
async def get_mistake(mistake_id: str, request: Request, response: Response, db: Session = Depends(get_db)):
    actor = resolve_actor(request, response, db, create_anon_if_missing=False)
    row = db.get(MistakeEntity, mistake_id)
    if not row or row.profile_id != actor.profile_id:
        raise HTTPException(status_code=404, detail={"code": "MISTAKE_NOT_FOUND", "message": f"Mistake '{mistake_id}' not found."})
    return _serialize_mistake(row)


@app.patch("/api/v1/mistakes/{mistake_id}")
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


@app.get("/api/v1/history")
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


@app.get("/api/v1/dashboard/summary")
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


@app.post("/api/v1/jobs/validation", status_code=202)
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
            modal_trigger=_get_modal_consumer_trigger() if settings.execution_provider == "modal" else None,
        )
    except QueueBackpressureError as exc:
        raise HTTPException(status_code=429, detail={"code": "QUEUE_AT_CAPACITY", "message": str(exc)}) from exc
    except BudgetExhaustedError as exc:
        raise HTTPException(status_code=503, detail={"code": "WORKER_BUDGET_EXHAUSTED", "message": str(exc)}) from exc
    except ModalConsumerUnavailableError as exc:
        raise HTTPException(status_code=503, detail={"code": "MODAL_CONSUMER_UNCONFIGURED", "message": str(exc)}) from exc

    return _serialize_job_with_session(db, job)


@app.post("/api/v1/jobs/test-suites", status_code=202)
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
            modal_trigger=_get_modal_consumer_trigger() if settings.execution_provider == "modal" else None,
        )
    except QueueBackpressureError as exc:
        raise HTTPException(status_code=429, detail={"code": "QUEUE_AT_CAPACITY", "message": str(exc)}) from exc
    except BudgetExhaustedError as exc:
        raise HTTPException(status_code=503, detail={"code": "WORKER_BUDGET_EXHAUSTED", "message": str(exc)}) from exc
    except ModalConsumerUnavailableError as exc:
        raise HTTPException(status_code=503, detail={"code": "MODAL_CONSUMER_UNCONFIGURED", "message": str(exc)}) from exc

    return _serialize_job_with_session(db, job)


@app.get("/api/v1/jobs/{job_id}")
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


@app.post("/api/v1/jobs/{job_id}/cancel")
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
    if settings.execution_provider == "modal":
        queued_modal = db.query(AsyncValidationJob).filter(AsyncValidationJob.status == "queued").first()
        if queued_modal is not None:
            try:
                _get_modal_consumer_trigger().trigger_consumer(job_id=queued_modal.job_id)
                modal_retriggered = True
            except ModalConsumerUnavailableError:
                modal_retriggered = False

    reconcile_result = ctrl.reconcile(db)
    return {
        "recovered_jobs": recovered,
        "finalizations_recovered": finalizations_recovered,
        "outbox_flush": outbox_flush,
        "modal_retriggered": modal_retriggered,
        **reconcile_result,
    }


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

    if settings.execution_provider == "modal":
        try:
            trigger_res = _get_modal_consumer_trigger().trigger_consumer(job_id=job_id)
        except ModalConsumerUnavailableError as exc:
            # Fail closed: never falsely return 202 if no durable Modal consumer accepted handoff (H1)
            raise HTTPException(
                status_code=503,
                detail={"code": "MODAL_CONSUMER_UNCONFIGURED", "message": str(exc)},
            ) from exc
        return {
            "status": "accepted_modal_provider",
            "job_id": job_id,
            "job_status": job.status,
            "execution_provider": "modal",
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
