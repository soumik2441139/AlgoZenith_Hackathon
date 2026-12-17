"""Unified Problem Import Orchestration Service.

Normalizes problems from Codeforces, LeetCode, CodeChef, AtCoder, and Competitive
Companion into the existing CodeDNA `Problem` + `ExternalProblemImport` tables.

Guarantees:
- Duplicate-resistant & idempotent per (profile_id, platform, external_problem_id).
- Preserves user-created modifications (`user_modified=True`) on re-import.
- Clearly labels official samples (`source="official_sample"`).
- Zero code execution during ingestion.
- Completely independent of the C++17 validation engine.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from database.models import ExternalProblemImport, Problem, utcnow

from .competitive_companion import normalize_competitive_companion_payload
from .platforms import (
    NormalizedExternalProblem,
    NormalizedSampleTestCase,
    PlatformAdapterRegistry,
    build_default_platform_registry,
)
from .resilience import IntegrationPermanentError


@dataclass(frozen=True)
class ProblemImportOutcome:
    action: str  # created | updated | unchanged
    import_id: str
    problem_id: str
    platform: str
    external_problem_id: str
    title: str
    original_url: Optional[str]
    source_attribution: str
    sample_count: int
    user_modified_preserved: bool

    def as_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "import_id": self.import_id,
            "problem_id": self.problem_id,
            "platform": self.platform,
            "external_problem_id": self.external_problem_id,
            "title": self.title,
            "original_url": self.original_url,
            "source_attribution": self.source_attribution,
            "sample_count": self.sample_count,
            "user_modified_preserved": self.user_modified_preserved,
        }


def normalize_competitive_companion_to_external(
    payload: Dict[str, Any],
    registry: Optional[PlatformAdapterRegistry] = None,
) -> NormalizedExternalProblem:
    """Convert a validated Competitive Companion JSON payload into NormalizedExternalProblem."""
    reg = registry or build_default_platform_registry()
    cc = normalize_competitive_companion_payload(payload)

    platform = "competitive_companion"
    ext_id = cc.suggested_slug
    contest_meta: Dict[str, Any] = {"source_group": cc.source_group}

    if cc.source_url:
        resolved = reg.resolve_by_url(cc.source_url)
        if resolved is not None:
            adapter, parsed = resolved
            platform = adapter.platform_id
            ext_id = parsed.get("external_problem_id") or cc.suggested_slug
            contest_meta.update({k: v for k, v in parsed.items() if k != "canonical_url"})

    samples = [
        NormalizedSampleTestCase(
            input_data=tc.input_data,
            output_data=tc.output_data,
            explanation="Official sample imported via Competitive Companion (not hidden judge coverage).",
            source="official_sample",
        )
        for tc in cc.sample_cases
    ]
    attribution = f"{platform.replace('_', ' ').title()} ({ext_id})" + (
        f" — {cc.source_url}" if cc.source_url else ""
    )
    problem = NormalizedExternalProblem(
        platform=platform,
        external_problem_id=ext_id,
        original_url=cc.source_url,
        title=cc.title,
        statement=(
            f"Imported via Competitive Companion from {cc.source_group}. "
            + (f"Original URL: {cc.source_url}" if cc.source_url else "")
        ).strip(),
        input_format="Standard input per original problem specification.",
        output_format="Standard output per original problem specification.",
        constraints=[
            f"Time limit: {cc.time_limit_ms} ms",
            f"Memory limit: {cc.memory_limit_mb} MB",
        ],
        sample_cases=samples,
        tags=[],
        difficulty=None,
        contest_metadata=contest_meta,
        source_attribution=attribution,
        time_limit_ms=cc.time_limit_ms,
        memory_limit_mb=cc.memory_limit_mb,
    )
    problem.validate_bounds()
    return problem


def normalize_platform_import_request(
    *,
    platform: Optional[str] = None,
    url: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    registry: Optional[PlatformAdapterRegistry] = None,
) -> NormalizedExternalProblem:
    """Resolve the appropriate platform adapter and normalize an import request."""
    reg = registry or build_default_platform_registry()
    merged = dict(payload or {})
    if url and "url" not in merged:
        merged["url"] = url

    if platform:
        pid = platform.strip().lower()
        if pid == "competitive_companion":
            return normalize_competitive_companion_to_external(merged, registry=reg)
        adapter = reg.get(pid)
        return adapter.normalize_import(merged)

    if url:
        resolved = reg.resolve_by_url(url)
        if resolved is None:
            raise IntegrationPermanentError(
                "Could not recognize a supported competitive programming platform from the provided URL."
            )
        adapter, _ = resolved
        return adapter.normalize_import(merged)

    raise IntegrationPermanentError("Either 'platform' or a supported problem 'url' is required.")


def upsert_imported_problem(
    db: Session,
    *,
    profile_id: str,
    normalized: NormalizedExternalProblem,
) -> ProblemImportOutcome:
    """Persist or idempotently update an imported external problem for `profile_id`.

    - Never creates duplicate rows for the same (profile_id, platform, external_problem_id).
    - Preserves user-created edits when `existing_import.user_modified` is True.
    """
    normalized.validate_bounds()
    fingerprint = normalized.compute_fingerprint()
    now = utcnow()

    sample_json = [
        {
            "input": tc.input_data,
            "output": tc.output_data,
            "explanation": tc.explanation,
            "source": tc.source,
        }
        for tc in normalized.sample_cases
    ]

    existing_import = (
        db.query(ExternalProblemImport)
        .filter(
            ExternalProblemImport.profile_id == profile_id,
            ExternalProblemImport.platform == normalized.platform,
            ExternalProblemImport.external_problem_id == normalized.external_problem_id,
        )
        .first()
    )

    if existing_import is not None:
        problem = db.get(Problem, existing_import.problem_id)
        if existing_import.import_fingerprint == fingerprint and problem is not None:
            return ProblemImportOutcome(
                action="unchanged",
                import_id=existing_import.import_id,
                problem_id=existing_import.problem_id,
                platform=existing_import.platform,
                external_problem_id=existing_import.external_problem_id,
                title=problem.title,
                original_url=existing_import.original_url,
                source_attribution=existing_import.source_attribution,
                sample_count=len(problem.sample_cases or []),
                user_modified_preserved=bool(existing_import.user_modified),
            )

        # Safe metadata update
        existing_import.original_url = normalized.original_url or existing_import.original_url
        existing_import.source_attribution = normalized.source_attribution
        existing_import.contest_metadata = dict(normalized.contest_metadata)
        existing_import.tags = list(normalized.tags)
        existing_import.difficulty = normalized.difficulty or existing_import.difficulty
        existing_import.import_fingerprint = fingerprint
        existing_import.updated_at = now

        if problem is not None and not existing_import.user_modified:
            problem.title = normalized.title
            problem.statement = normalized.statement
            problem.input_format = normalized.input_format
            problem.output_format = normalized.output_format
            problem.constraints = list(normalized.constraints)
            if sample_json:
                problem.sample_cases = sample_json
            if normalized.difficulty:
                problem.difficulty = normalized.difficulty[:32]

        db.commit()
        return ProblemImportOutcome(
            action="updated",
            import_id=existing_import.import_id,
            problem_id=existing_import.problem_id,
            platform=existing_import.platform,
            external_problem_id=existing_import.external_problem_id,
            title=problem.title if problem is not None else normalized.title,
            original_url=existing_import.original_url,
            source_attribution=existing_import.source_attribution,
            sample_count=len(sample_json) if not existing_import.user_modified else len((problem.sample_cases if problem else []) or []),
            user_modified_preserved=bool(existing_import.user_modified),
        )

    problem_id = normalized.compute_internal_problem_id(profile_id)
    problem = db.get(Problem, problem_id)
    if problem is None:
        problem = Problem(
            problem_id=problem_id,
            title=normalized.title,
            difficulty=(normalized.difficulty or "Imported")[:32],
            category="external_import",
            statement=normalized.statement,
            input_format=normalized.input_format,
            output_format=normalized.output_format,
            constraints=list(normalized.constraints),
            formal_schema={},
            sample_cases=sample_json,
            default_strategies=[],
            hints=[],
            reference_solution="",
            flawed_candidate="",
            known_counterexamples=[],
            extra_mutants=[],
            supported_languages=["cpp17"],
            is_curated=False,
            created_at=now,
        )
        db.add(problem)

    import_row = ExternalProblemImport(
        import_id=f"imp_{uuid.uuid4().hex[:16]}",
        profile_id=profile_id,
        problem_id=problem_id,
        platform=normalized.platform,
        external_problem_id=normalized.external_problem_id,
        original_url=normalized.original_url,
        source_attribution=normalized.source_attribution,
        contest_metadata=dict(normalized.contest_metadata),
        tags=list(normalized.tags),
        difficulty=normalized.difficulty,
        import_fingerprint=fingerprint,
        user_modified=False,
        imported_at=now,
        updated_at=now,
    )
    db.add(import_row)
    db.commit()

    return ProblemImportOutcome(
        action="created",
        import_id=import_row.import_id,
        problem_id=problem_id,
        platform=import_row.platform,
        external_problem_id=import_row.external_problem_id,
        title=problem.title,
        original_url=import_row.original_url,
        source_attribution=import_row.source_attribution,
        sample_count=len(sample_json),
        user_modified_preserved=False,
    )


def list_actor_imports(db: Session, *, profile_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    rows = (
        db.query(ExternalProblemImport)
        .filter(ExternalProblemImport.profile_id == profile_id)
        .order_by(ExternalProblemImport.updated_at.desc())
        .limit(max(1, min(limit, 100)))
        .all()
    )
    results: List[Dict[str, Any]] = []
    for row in rows:
        prob = db.get(Problem, row.problem_id)
        results.append(
            {
                "import_id": row.import_id,
                "problem_id": row.problem_id,
                "platform": row.platform,
                "external_problem_id": row.external_problem_id,
                "title": prob.title if prob else row.external_problem_id,
                "original_url": row.original_url,
                "source_attribution": row.source_attribution,
                "tags": list(row.tags or []),
                "difficulty": row.difficulty,
                "contest_metadata": dict(row.contest_metadata or {}),
                "sample_count": len((prob.sample_cases if prob else []) or []),
                "user_modified": bool(row.user_modified),
                "imported_at": row.imported_at.isoformat() if row.imported_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
        )
    return results
