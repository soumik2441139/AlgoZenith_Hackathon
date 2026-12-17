"""LeetCode platform adapter (permitted user-driven & Competitive Companion workflow only).

Important honesty & compliance constraint:
  LeetCode does not provide an officially documented public REST API for bulk problem
  statement extraction, and automated scraping or private GraphQL abuse is prohibited.
  CodeDNA therefore supports LeetCode exclusively through:
    1. Canonical URL parsing (`leetcode.com/problems/<slug>/`)
    2. User-driven structured metadata/sample/solution import
    3. Competitive Companion payloads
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

_LC_URL_RE = re.compile(r"^https?://(?:www\.)?leetcode\.com/problems/([a-z0-9-]+)/?", re.IGNORECASE)


class LeetCodePlatformAdapter:
    """Permitted user-driven LeetCode problem import adapter (zero scraping)."""

    platform_id = "leetcode"
    display_name = "LeetCode"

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
            rate_limit_note="User-driven import only; zero automated requests to LeetCode servers.",
            data_restrictions=[
                "LeetCode does not publish an official public problem-statement API.",
                "CodeDNA does not use undocumented GraphQL endpoints or HTML scraping.",
                "Users provide problem metadata/samples via Competitive Companion or structured import.",
            ],
            known_limitations=[
                "Automated problem search and statement fetching are intentionally disabled to respect LeetCode ToS.",
                "Premium/paywalled problems are never fetched automatically.",
            ],
        )

    def get_status(self) -> IntegrationStatus:
        return build_default_status(
            platform_id=self.platform_id,
            display_name=self.display_name,
            readiness=IntegrationReadiness.READY,
            summary="User-driven URL & Competitive Companion import ready (no private GraphQL scraping).",
            capabilities=[
                "problem_url_parsing",
                "user_driven_structured_import",
                "competitive_companion_compatible",
            ],
        )

    def parse_url(self, url: str) -> Optional[Dict[str, str]]:
        m = _LC_URL_RE.match((url or "").strip())
        if not m:
            return None
        slug = m.group(1).lower()
        return {
            "slug": slug,
            "external_problem_id": slug,
            "canonical_url": f"https://leetcode.com/problems/{slug}/",
        }

    def normalize_import(self, payload: Dict[str, Any]) -> NormalizedExternalProblem:
        if not isinstance(payload, dict):
            raise IntegrationPermanentError("LeetCode import payload must be a JSON object.")

        parsed = self.parse_url(str(payload.get("url") or ""))
        slug = str(payload.get("external_problem_id") or payload.get("slug") or (parsed["slug"] if parsed else "")).strip().lower()
        if not slug:
            raise IntegrationPermanentError("LeetCode import requires a valid problem URL or problem slug.")

        original_url = parsed["canonical_url"] if parsed else f"https://leetcode.com/problems/{slug}/"
        default_title = " ".join(part.capitalize() for part in slug.split("-"))
        title = str(payload.get("title") or payload.get("name") or default_title).strip()
        statement = str(
            payload.get("statement")
            or f"User-imported LeetCode problem '{title}'. See original URL for the official problem statement."
        ).strip()

        raw_samples = payload.get("sample_cases") or payload.get("tests") or []
        samples: List[NormalizedSampleTestCase] = []
        if isinstance(raw_samples, list):
            for tc in raw_samples:
                if isinstance(tc, dict) and isinstance(tc.get("input"), str) and isinstance(tc.get("output"), str):
                    samples.append(NormalizedSampleTestCase(input_data=tc["input"], output_data=tc["output"]))

        tags = [str(t).strip() for t in (payload.get("tags") or []) if isinstance(t, str) and t.strip()]
        difficulty = str(payload["difficulty"]).strip() if payload.get("difficulty") else None
        constraints = [str(c).strip() for c in (payload.get("constraints") or []) if isinstance(c, str) and c.strip()]
        if not constraints:
            constraints = ["User-supplied constraints (refer to LeetCode problem description)."]

        problem = NormalizedExternalProblem(
            platform=self.platform_id,
            external_problem_id=slug,
            original_url=original_url,
            title=title,
            statement=statement,
            input_format=str(payload.get("input_format") or "Standard stdin harness adapted for C++17 validation."),
            output_format=str(payload.get("output_format") or "Standard stdout output."),
            constraints=constraints,
            sample_cases=samples,
            tags=tags,
            difficulty=difficulty,
            contest_metadata={"contest_slug": payload.get("contest_slug")},
            source_attribution=f"LeetCode ({slug}) — {original_url}",
            time_limit_ms=max(100, min(int(payload.get("time_limit_ms") or 2000), 10_000)),
            memory_limit_mb=max(16, min(int(payload.get("memory_limit_mb") or 256), 1024)),
        )
        problem.validate_bounds()
        return problem
