"""AtCoder platform adapter (contest/task URL parsing + Competitive Companion & structured import).

Preserves official AtCoder contest and task identifiers (`abc350_a`, etc.) without
unauthorized HTML scraping of AtCoder pages.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ..base import IntegrationReadiness, IntegrationStatus
from ..resilience import IntegrationPermanentError
from .base import (
    NormalizedExternalProblem,
    NormalizedSampleTestCase,
    PlatformCapabilities,
    build_default_status,
)

_ATCODER_URL_RE = re.compile(
    r"^https?://atcoder\.jp/contests/([a-z0-9_-]+)/tasks/([a-z0-9_-]+)/?",
    re.IGNORECASE,
)


class AtCoderPlatformAdapter:
    """AtCoder problem import adapter preserving contest/task identifiers (zero scraping)."""

    platform_id = "atcoder"
    display_name = "AtCoder"

    def get_capabilities(self) -> PlatformCapabilities:
        return PlatformCapabilities(
            platform_id=self.platform_id,
            display_name=self.display_name,
            supports_problem_search=False,
            supports_direct_api_metadata=False,
            supports_direct_statement_fetch=False,
            supports_direct_sample_fetch=False,
            supports_competitive_companion_import=True,
            supports_manual_structured_import=True,
            requires_authentication=False,
            rate_limit_note="User-driven / Competitive Companion import; zero automated scraping.",
            data_restrictions=[
                "Hidden judge testcases are never accessed.",
                "Statements and samples are imported via Competitive Companion or user-provided input.",
            ],
            known_limitations=[
                "Direct HTML scraping of atcoder.jp is intentionally omitted.",
            ],
        )

    def get_status(self) -> IntegrationStatus:
        return build_default_status(
            platform_id=self.platform_id,
            display_name=self.display_name,
            readiness=IntegrationReadiness.READY,
            summary="AtCoder contest/task URL & Competitive Companion import ready (zero scraping).",
            capabilities=[
                "contest_task_url_parsing",
                "competitive_companion_compatible",
                "user_driven_structured_import",
            ],
        )

    def parse_url(self, url: str) -> Optional[Dict[str, str]]:
        m = _ATCODER_URL_RE.match((url or "").strip())
        if not m:
            return None
        contest_id = m.group(1).lower()
        task_id = m.group(2).lower()
        return {
            "contest_id": contest_id,
            "task_id": task_id,
            "external_problem_id": task_id,
            "canonical_url": f"https://atcoder.jp/contests/{contest_id}/tasks/{task_id}",
        }

    def normalize_import(self, payload: Dict[str, Any]) -> NormalizedExternalProblem:
        if not isinstance(payload, dict):
            raise IntegrationPermanentError("AtCoder import payload must be a JSON object.")

        parsed = self.parse_url(str(payload.get("url") or ""))
        contest_id = str(payload.get("contest_id") or (parsed["contest_id"] if parsed else "")).strip().lower()
        task_id = str(payload.get("task_id") or payload.get("external_problem_id") or (parsed["task_id"] if parsed else "")).strip().lower()
        if not task_id:
            raise IntegrationPermanentError("AtCoder import requires a valid task URL or task_id.")

        original_url = (
            parsed["canonical_url"]
            if parsed
            else (f"https://atcoder.jp/contests/{contest_id}/tasks/{task_id}" if contest_id else None)
        )
        title = str(payload.get("title") or payload.get("name") or f"AtCoder {task_id}").strip()
        statement = str(
            payload.get("statement")
            or f"Imported from AtCoder ({task_id}). Refer to the original URL for the official problem statement."
        ).strip()

        raw_samples = payload.get("sample_cases") or payload.get("tests") or []
        samples: List[NormalizedSampleTestCase] = []
        if isinstance(raw_samples, list):
            for tc in raw_samples:
                if isinstance(tc, dict) and isinstance(tc.get("input"), str) and isinstance(tc.get("output"), str):
                    samples.append(NormalizedSampleTestCase(input_data=tc["input"], output_data=tc["output"]))

        tags = [str(t).strip() for t in (payload.get("tags") or []) if isinstance(t, str) and t.strip()]
        constraints = [str(c).strip() for c in (payload.get("constraints") or []) if isinstance(c, str) and c.strip()]
        if not constraints:
            constraints = [
                f"Time limit: {int(payload.get('time_limit_ms') or 2000)} ms",
                f"Memory limit: {int(payload.get('memory_limit_mb') or 1024)} MB",
            ]

        problem = NormalizedExternalProblem(
            platform=self.platform_id,
            external_problem_id=task_id,
            original_url=original_url,
            title=title,
            statement=statement,
            input_format=str(payload.get("input_format") or "Standard input per AtCoder task specification."),
            output_format=str(payload.get("output_format") or "Standard output per AtCoder task specification."),
            constraints=constraints,
            sample_cases=samples,
            tags=tags,
            difficulty=str(payload["difficulty"]).strip() if payload.get("difficulty") else None,
            contest_metadata={"contest_id": contest_id or None, "task_id": task_id},
            source_attribution=f"AtCoder ({task_id})" + (f" — {original_url}" if original_url else ""),
            time_limit_ms=max(100, min(int(payload.get("time_limit_ms") or 2000), 10_000)),
            memory_limit_mb=max(16, min(int(payload.get("memory_limit_mb") or 1024), 1024)),
        )
        problem.validate_bounds()
        return problem
