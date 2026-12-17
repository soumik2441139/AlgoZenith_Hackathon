"""Codeforces platform adapter using official Codeforces API contracts (zero scraping).

Official API reference:
  - https://codeforces.com/api/problemset.problems (public problem metadata, tags, rating)
  - https://codeforces.com/api/contest.list (public contest metadata)

Important honesty constraint:
  The official Codeforces API returns problem metadata, tags, ratings, and contest IDs,
  NOT full HTML problem statements or hidden judge testcases. Full statements and official
  samples are imported via Competitive Companion or user-provided structured input.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ..base import IntegrationReadiness, IntegrationStatus
from ..resilience import IntegrationMalformedResponseError, IntegrationPermanentError
from .base import (
    NormalizedExternalProblem,
    NormalizedSampleTestCase,
    PlatformCapabilities,
    build_default_status,
)

CODEFORCES_API_BASE = "https://codeforces.com/api"

_CF_URL_PATTERNS = (
    re.compile(r"^https?://(?:www\.)?codeforces\.com/problemset/problem/(\d+)/([A-Za-z0-9]+)/?"),
    re.compile(r"^https?://(?:www\.)?codeforces\.com/contest/(\d+)/problem/([A-Za-z0-9]+)/?"),
    re.compile(r"^https?://(?:www\.)?codeforces\.com/gym/(\d+)/problem/([A-Za-z0-9]+)/?"),
)


class CodeforcesPlatformAdapter:
    """Codeforces adapter supporting official API normalization and URL/user-driven import."""

    platform_id = "codeforces"
    display_name = "Codeforces"

    def get_capabilities(self) -> PlatformCapabilities:
        return PlatformCapabilities(
            platform_id=self.platform_id,
            display_name=self.display_name,
            supports_problem_search=True,
            supports_direct_api_metadata=True,
            supports_direct_statement_fetch=False,
            supports_direct_sample_fetch=False,
            supports_competitive_companion_import=True,
            supports_manual_structured_import=True,
            requires_authentication=False,
            rate_limit_note="Official Codeforces API enforces <= 1 request per 2 seconds per IP.",
            data_restrictions=[
                "Official API provides metadata, tags, rating, and contest IDs only.",
                "Hidden judge testcases are never accessible via Codeforces API.",
                "No HTML scraping is performed; use Competitive Companion for samples/statements.",
            ],
            known_limitations=[
                "Direct API import creates a metadata-backed problem record; attach official samples via Competitive Companion or manual entry.",
            ],
        )

    def get_status(self) -> IntegrationStatus:
        return build_default_status(
            platform_id=self.platform_id,
            display_name=self.display_name,
            readiness=IntegrationReadiness.READY,
            summary="Official Codeforces API normalization & URL/Competitive Companion import ready (live API probe deferred until testing).",
            capabilities=[
                "official_api_metadata_normalization",
                "problem_url_parsing",
                "tags_and_rating_import",
                "competitive_companion_compatible",
            ],
        )

    def parse_url(self, url: str) -> Optional[Dict[str, str]]:
        clean = (url or "").strip()
        for pattern in _CF_URL_PATTERNS:
            m = pattern.match(clean)
            if m:
                contest_id, index = m.group(1), m.group(2).upper()
                return {
                    "contest_id": contest_id,
                    "problem_index": index,
                    "external_problem_id": f"{contest_id}{index}",
                    "canonical_url": f"https://codeforces.com/problemset/problem/{contest_id}/{index}",
                }
        return None

    def normalize_api_problemset_response(
        self,
        api_response: Dict[str, Any],
        *,
        query: str = "",
        tag: str = "",
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """Normalize an official `problemset.problems` JSON response for problem search."""
        if not isinstance(api_response, dict) or api_response.get("status") != "OK":
            raise IntegrationMalformedResponseError("Codeforces API response did not return status='OK'.")
        result = api_response.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("problems"), list):
            raise IntegrationMalformedResponseError("Codeforces API response missing 'result.problems'.")

        q_lower = query.strip().lower()
        t_lower = tag.strip().lower()
        matches: List[Dict[str, Any]] = []
        for item in result["problems"]:
            if not isinstance(item, dict):
                continue
            cid = item.get("contestId")
            idx = str(item.get("index") or "").upper()
            name = str(item.get("name") or "").strip()
            tags = [str(t) for t in (item.get("tags") or []) if isinstance(t, str)]
            if not cid or not idx or not name:
                continue
            ext_id = f"{cid}{idx}"
            if q_lower and q_lower not in name.lower() and q_lower not in ext_id.lower():
                continue
            if t_lower and t_lower not in [t.lower() for t in tags]:
                continue
            matches.append(
                {
                    "platform": self.platform_id,
                    "external_problem_id": ext_id,
                    "contest_id": str(cid),
                    "problem_index": idx,
                    "title": name,
                    "difficulty": str(item["rating"]) if item.get("rating") is not None else None,
                    "tags": tags,
                    "original_url": f"https://codeforces.com/problemset/problem/{cid}/{idx}",
                }
            )
            if len(matches) >= max(1, min(limit, 50)):
                break
        return matches

    def normalize_import(self, payload: Dict[str, Any]) -> NormalizedExternalProblem:
        """Normalize a Codeforces problem payload (from official API, URL, or user input)."""
        if not isinstance(payload, dict):
            raise IntegrationPermanentError("Codeforces import payload must be a JSON object.")

        parsed = self.parse_url(str(payload.get("url") or ""))
        contest_id = str(payload.get("contest_id") or (parsed["contest_id"] if parsed else "")).strip()
        index = str(payload.get("problem_index") or (parsed["problem_index"] if parsed else "")).strip().upper()
        ext_id = str(payload.get("external_problem_id") or (f"{contest_id}{index}" if contest_id and index else "")).strip()
        if not ext_id:
            raise IntegrationPermanentError("Codeforces import requires a valid URL or contest_id + problem_index.")

        original_url = (
            str(payload.get("url") or "").strip()
            or (parsed["canonical_url"] if parsed else f"https://codeforces.com/problemset/problem/{contest_id}/{index}")
        )
        title = str(payload.get("title") or payload.get("name") or f"Codeforces {ext_id}").strip()
        statement = str(
            payload.get("statement")
            or f"Imported from Codeforces ({ext_id}). Refer to original problem URL for the official statement."
        ).strip()

        raw_samples = payload.get("sample_cases") or payload.get("tests") or []
        samples: List[NormalizedSampleTestCase] = []
        if isinstance(raw_samples, list):
            for tc in raw_samples:
                if isinstance(tc, dict) and isinstance(tc.get("input"), str) and isinstance(tc.get("output"), str):
                    samples.append(
                        NormalizedSampleTestCase(
                            input_data=tc["input"],
                            output_data=tc["output"],
                        )
                    )

        tags = [str(t).strip() for t in (payload.get("tags") or []) if isinstance(t, str) and t.strip()]
        rating = payload.get("rating") or payload.get("difficulty")
        difficulty = str(rating) if rating is not None else None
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
            input_format=str(payload.get("input_format") or "Standard input per Codeforces problem specification."),
            output_format=str(payload.get("output_format") or "Standard output per Codeforces problem specification."),
            constraints=constraints,
            sample_cases=samples,
            tags=tags,
            difficulty=difficulty,
            contest_metadata={
                "contest_id": contest_id or None,
                "problem_index": index or None,
                "contest_name": payload.get("contest_name"),
            },
            source_attribution=f"Codeforces ({ext_id}) — {original_url}",
            time_limit_ms=max(100, min(int(payload.get("time_limit_ms") or 1000), 10_000)),
            memory_limit_mb=max(16, min(int(payload.get("memory_limit_mb") or 256), 1024)),
        )
        problem.validate_bounds()
        return problem
