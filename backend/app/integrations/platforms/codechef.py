"""CodeChef platform adapter (permitted URL/Competitive Companion & structured import).

Important honesty & compliance constraint:
  CodeChef does not expose an unauthenticated public API for fetching full problem
  statements or hidden testcases. CodeDNA supports CodeChef via canonical URL parsing,
  Competitive Companion ingestion, and user-supplied structured metadata/samples.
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

_CC_URL_PATTERNS = (
    re.compile(r"^https?://(?:www\.)?codechef\.com/problems/([A-Za-z0-9_]+)/?", re.IGNORECASE),
    re.compile(r"^https?://(?:www\.)?codechef\.com/([A-Za-z0-9_]+)/problems/([A-Za-z0-9_]+)/?", re.IGNORECASE),
)


class CodeChefPlatformAdapter:
    """Permitted CodeChef problem import adapter (zero scraping)."""

    platform_id = "codechef"
    display_name = "CodeChef"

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
                "Hidden judge testcases and private user submissions are never accessed.",
                "No unauthorized scraping of CodeChef pages.",
            ],
            known_limitations=[
                "Requires Competitive Companion or user-provided metadata/samples for full statement and sample coverage.",
            ],
        )

    def get_status(self) -> IntegrationStatus:
        return build_default_status(
            platform_id=self.platform_id,
            display_name=self.display_name,
            readiness=IntegrationReadiness.READY,
            summary="CodeChef URL & Competitive Companion import ready (zero scraping).",
            capabilities=[
                "problem_url_parsing",
                "contest_problem_attribution",
                "competitive_companion_compatible",
            ],
        )

    def parse_url(self, url: str) -> Optional[Dict[str, str]]:
        clean = (url or "").strip()
        m_plain = _CC_URL_PATTERNS[0].match(clean)
        if m_plain:
            code = m_plain.group(1).upper()
            return {
                "contest_code": "PRACTICE",
                "problem_code": code,
                "external_problem_id": code,
                "canonical_url": f"https://www.codechef.com/problems/{code}",
            }
        m_contest = _CC_URL_PATTERNS[1].match(clean)
        if m_contest:
            contest = m_contest.group(1).upper()
            code = m_contest.group(2).upper()
            return {
                "contest_code": contest,
                "problem_code": code,
                "external_problem_id": f"{contest}:{code}",
                "canonical_url": f"https://www.codechef.com/{contest}/problems/{code}",
            }
        return None

    def normalize_import(self, payload: Dict[str, Any]) -> NormalizedExternalProblem:
        if not isinstance(payload, dict):
            raise IntegrationPermanentError("CodeChef import payload must be a JSON object.")

        parsed = self.parse_url(str(payload.get("url") or ""))
        ext_id = str(payload.get("external_problem_id") or payload.get("problem_code") or (parsed["external_problem_id"] if parsed else "")).strip().upper()
        if not ext_id:
            raise IntegrationPermanentError("CodeChef import requires a valid URL or problem_code.")

        original_url = parsed["canonical_url"] if parsed else f"https://www.codechef.com/problems/{ext_id}"
        title = str(payload.get("title") or payload.get("name") or f"CodeChef {ext_id}").strip()
        statement = str(
            payload.get("statement")
            or f"Imported from CodeChef ({ext_id}). Refer to the original URL for the official problem statement."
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
                f"Time limit: {int(payload.get('time_limit_ms') or 1000)} ms",
                f"Memory limit: {int(payload.get('memory_limit_mb') or 256)} MB",
            ]

        problem = NormalizedExternalProblem(
            platform=self.platform_id,
            external_problem_id=ext_id,
            original_url=original_url,
            title=title,
            statement=statement,
            input_format=str(payload.get("input_format") or "Standard input per CodeChef problem specification."),
            output_format=str(payload.get("output_format") or "Standard output per CodeChef problem specification."),
            constraints=constraints,
            sample_cases=samples,
            tags=tags,
            difficulty=str(payload["difficulty"]).strip() if payload.get("difficulty") else None,
            contest_metadata={"contest_code": (parsed["contest_code"] if parsed else payload.get("contest_code"))},
            source_attribution=f"CodeChef ({ext_id}) — {original_url}",
            time_limit_ms=max(100, min(int(payload.get("time_limit_ms") or 1000), 10_000)),
            memory_limit_mb=max(16, min(int(payload.get("memory_limit_mb") or 256), 1024)),
        )
        problem.validate_bounds()
        return problem
