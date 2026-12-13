"""CodeDNA Main Application Backend (FastAPI)."""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from sqlalchemy import desc
from sqlalchemy.orm import Session

from backend.app.adapters.service_adapters import (
    AIServiceAdapter,
    ServiceUnavailableError,
    ValidationEngineAdapter,
)
from backend.app.config.settings import settings
from backend.app.orchestration.workflow import (
    run_problem_setter_evaluation,
    run_programmer_validation,
)
from backend.app.schemas.contracts import (
    MistakeUpdateRequest,
    ProblemCreateRequest,
    RevalidateRequest,
    SCHEMA_VERSION,
    TestSuiteEvaluateRequest,
    ValidationSessionRequest,
)
from database.db import DEFAULT_PROFILE_ID, get_db, init_db
from database.models import (
    AIAnalysisRecord,
    MistakeEntity,
    MutationReportRecord,
    Problem,
    SubmissionRecord,
    TestResultRecord,
    ValidationSession,
)


def _resolve_profile_id(request: Request) -> str:
    """Scope submissions, history, and Mistake Memory to each visitor's X-Profile-ID."""
    raw = (request.headers.get("X-Profile-ID") or request.query_params.get("profile_id") or "").strip()
    if raw and re.fullmatch(r"[A-Za-z0-9_\-]{4,64}", raw):
        return raw
    return DEFAULT_PROFILE_ID


@asynccontextmanager
async def lifespan(_app: FastAPI):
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


@app.get("/api/v1/services/status")
async def services_status():
    ai_adapter, validation_adapter = _get_adapters()
    ai_health = await ai_adapter.health()
    val_health = await validation_adapter.health()
    return {
        "backend": {"status": "ok", "mode": "live"},
        "ai_service": {**ai_health, "configured_url": settings.ai_service_url},
        "validation_engine": {**val_health, "configured_url": settings.validation_engine_url},
        "database": {"status": "ok", "engine": "sqlite"},
        "config": {
            "use_mock_ai": settings.use_mock_ai,
            "use_mock_validation": settings.use_mock_validation,
            "service_timeout_seconds": settings.service_timeout_seconds,
            "max_source_bytes": settings.max_source_bytes,
        },
    }


@app.get("/api/v1/capabilities")
async def capabilities():
    return {
        "schema_version": SCHEMA_VERSION,
        "supported_languages": ["cpp17"],
        "max_source_bytes": settings.max_source_bytes,
        "test_count_range": {"min": 5, "max": 200, "default": 30},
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
async def create_problem(req: ProblemCreateRequest, db: Session = Depends(get_db)):
    if db.get(Problem, req.problem_id):
        raise HTTPException(status_code=409, detail={"code": "PROBLEM_EXISTS", "message": f"Problem '{req.problem_id}' already exists."})
    if len(req.reference_solution.encode("utf-8")) > settings.max_source_bytes:
        raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": "Reference solution exceeds max allowed size."})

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
    db: Session = Depends(get_db),
):
    if len(req.source_code.encode("utf-8")) > settings.max_source_bytes:
        raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": "Source code exceeds configured size limit."})
    problem = db.get(Problem, req.problem_id)
    if not problem:
        raise HTTPException(status_code=404, detail={"code": "PROBLEM_NOT_FOUND", "message": f"Problem '{req.problem_id}' not found."})

    profile_id = _resolve_profile_id(request)
    ai_adapter, validation_adapter = _get_adapters()
    session = await run_programmer_validation(
        db=db,
        problem=problem,
        req=req,
        ai_adapter=ai_adapter,
        validation_adapter=validation_adapter,
        parent_submission_id=req.parent_submission_id,
        profile_id=profile_id,
    )
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/validation/sessions/{session_id}")
async def get_validation_session(session_id: str, request: Request, db: Session = Depends(get_db)):
    profile_id = _resolve_profile_id(request)
    session = db.get(ValidationSession, session_id)
    if not session or session.profile_id != profile_id:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND", "message": f"Session '{session_id}' not found."})
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/validation/sessions/{session_id}/results")
async def get_validation_results(session_id: str, request: Request, db: Session = Depends(get_db)):
    profile_id = _resolve_profile_id(request)
    session = db.get(ValidationSession, session_id)
    if not session or session.profile_id != profile_id:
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
async def get_validation_hints(session_id: str, request: Request, db: Session = Depends(get_db)):
    profile_id = _resolve_profile_id(request)
    session = db.get(ValidationSession, session_id)
    if not session or session.profile_id != profile_id:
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
    db: Session = Depends(get_db),
):
    if len(req.source_code.encode("utf-8")) > settings.max_source_bytes:
        raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": "Source code exceeds configured size limit."})
    profile_id = _resolve_profile_id(request)
    prev = db.get(ValidationSession, session_id)
    if not prev or prev.profile_id != profile_id:
        raise HTTPException(status_code=404, detail={"code": "SESSION_NOT_FOUND", "message": f"Session '{session_id}' not found."})
    problem = db.get(Problem, prev.problem_id)
    if not problem:
        raise HTTPException(status_code=404, detail={"code": "PROBLEM_NOT_FOUND", "message": "Associated problem not found."})

    ai_adapter, validation_adapter = _get_adapters()
    new_session = await run_programmer_validation(
        db=db,
        problem=problem,
        req=req,
        ai_adapter=ai_adapter,
        validation_adapter=validation_adapter,
        parent_submission_id=prev.submission_id,
        profile_id=profile_id,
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
    db: Session = Depends(get_db),
):
    problem = db.get(Problem, req.problem_id)
    if not problem:
        raise HTTPException(status_code=404, detail={"code": "PROBLEM_NOT_FOUND", "message": f"Problem '{req.problem_id}' not found."})
    for m in req.mutants:
        if len(m.source_code.encode("utf-8")) > settings.max_source_bytes:
            raise HTTPException(status_code=413, detail={"code": "SOURCE_TOO_LARGE", "message": f"Mutant '{m.name}' exceeds size limit."})

    profile_id = _resolve_profile_id(request)
    ai_adapter, validation_adapter = _get_adapters()
    try:
        session = await run_problem_setter_evaluation(
            db=db,
            problem=problem,
            req=req,
            ai_adapter=ai_adapter,
            validation_adapter=validation_adapter,
            profile_id=profile_id,
        )
    except ServiceUnavailableError as exc:
        raise HTTPException(status_code=503, detail=exc.structured_error.model_dump()) from exc
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/test-suites/{session_id}")
async def get_test_suite(session_id: str, request: Request, db: Session = Depends(get_db)):
    profile_id = _resolve_profile_id(request)
    session = db.get(ValidationSession, session_id)
    if not session or session.mode != "problem_setter" or session.profile_id != profile_id:
        raise HTTPException(status_code=404, detail={"code": "TEST_SUITE_NOT_FOUND", "message": f"Problem setter session '{session_id}' not found."})
    return _serialize_session(db, session, include_details=True)


@app.get("/api/v1/test-suites/{session_id}/export")
async def export_test_suite(
    session_id: str,
    request: Request,
    format: str = Query("json", pattern=r"^(json|txt|md)$"),
    db: Session = Depends(get_db),
):
    profile_id = _resolve_profile_id(request)
    session = db.get(ValidationSession, session_id)
    if not session or session.mode != "problem_setter" or session.profile_id != profile_id:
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
    md = [
        f"# CodeDNA Evidence Report — {data['problem_title']}",
        "",
        f"- **Session ID:** `{session_id}`",
        f"- **Data Source:** `{data['data_source']}` ({'SIMULATED' if data['is_simulated'] else 'LIVE EXECUTION'})",
        f"- **Mutation Detection Rate:** {mut.get('mutation_detection_rate', 0)}%",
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
    category: str | None = None,
    correction_status: str | None = None,
    include_simulated: bool = Query(True),
    db: Session = Depends(get_db),
):
    profile_id = _resolve_profile_id(request)
    q = db.query(MistakeEntity).filter(MistakeEntity.profile_id == profile_id)
    if not include_simulated:
        q = q.filter(MistakeEntity.is_simulated.is_(False))
    if category:
        q = q.filter(MistakeEntity.category == category)
    if correction_status:
        q = q.filter(MistakeEntity.correction_status == correction_status)
    rows = q.order_by(desc(MistakeEntity.last_observed_at)).all()
    return [_serialize_mistake(m) for m in rows]


@app.get("/api/v1/mistakes/summary")
async def mistakes_summary(request: Request, db: Session = Depends(get_db)):
    profile_id = _resolve_profile_id(request)
    rows = db.query(MistakeEntity).filter(MistakeEntity.profile_id == profile_id).all()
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
async def get_mistake(mistake_id: str, request: Request, db: Session = Depends(get_db)):
    profile_id = _resolve_profile_id(request)
    row = db.get(MistakeEntity, mistake_id)
    if not row or row.profile_id != profile_id:
        raise HTTPException(status_code=404, detail={"code": "MISTAKE_NOT_FOUND", "message": f"Mistake '{mistake_id}' not found."})
    return _serialize_mistake(row)


@app.patch("/api/v1/mistakes/{mistake_id}")
async def update_mistake(mistake_id: str, req: MistakeUpdateRequest, request: Request, db: Session = Depends(get_db)):
    profile_id = _resolve_profile_id(request)
    row = db.get(MistakeEntity, mistake_id)
    if not row or row.profile_id != profile_id:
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
    mode: str | None = None,
    problem_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    profile_id = _resolve_profile_id(request)
    q = db.query(ValidationSession).filter(ValidationSession.profile_id == profile_id)
    if mode:
        q = q.filter(ValidationSession.mode == mode)
    if problem_id:
        q = q.filter(ValidationSession.problem_id == problem_id)
    rows = q.order_by(desc(ValidationSession.started_at)).limit(limit).all()
    return [_serialize_session(db, s, include_details=False) for s in rows]


@app.get("/api/v1/dashboard/summary")
async def dashboard_summary(request: Request, db: Session = Depends(get_db)):
    profile_id = _resolve_profile_id(request)
    sessions = (
        db.query(ValidationSession)
        .filter(ValidationSession.profile_id == profile_id)
        .order_by(desc(ValidationSession.started_at))
        .all()
    )
    session_ids = [s.session_id for s in sessions]
    mistakes = db.query(MistakeEntity).filter(MistakeEntity.profile_id == profile_id).all()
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

    avg_mutation_rate = (
        round(sum(r.mutation_detection_rate for r in mutation_reports) / len(mutation_reports), 1)
        if mutation_reports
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
