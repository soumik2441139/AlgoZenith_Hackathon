"""Competitive Companion JSON payload ingestion (zero scraping, strict bounds).

Supports standard Competitive Companion browser-extension JSON payloads so
competitive programmers can import problem metadata and sample cases cleanly.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .base import IntegrationReadiness, IntegrationStatus

MAX_PAYLOAD_BYTES = 128 * 1024  # 128 KiB hard ceiling
MAX_SAMPLE_TESTS = 20
MAX_SAMPLE_IO_CHARS = 16_384
MAX_TITLE_LENGTH = 200
MAX_GROUP_LENGTH = 200
MAX_URL_LENGTH = 512

_SLUG_RE = re.compile(r"[^a-z0-9]+")


class CompetitiveCompanionValidationError(ValueError):
    """Raised when an incoming Competitive Companion payload violates bounds/schema."""


@dataclass(frozen=True)
class NormalizedSampleCase:
    input_data: str
    output_data: str


@dataclass(frozen=True)
class NormalizedImportedProblem:
    """Normalized, safe internal representation of an imported problem."""

    import_fingerprint: str
    suggested_slug: str
    title: str
    source_group: str
    source_url: Optional[str]
    time_limit_ms: int
    memory_limit_mb: int
    sample_cases: List[NormalizedSampleCase] = field(default_factory=list)
    duplicate_detected: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "import_fingerprint": self.import_fingerprint,
            "suggested_slug": self.suggested_slug,
            "title": self.title,
            "source_group": self.source_group,
            "source_url": self.source_url,
            "time_limit_ms": self.time_limit_ms,
            "memory_limit_mb": self.memory_limit_mb,
            "sample_cases": [
                {"input": tc.input_data, "output": tc.output_data}
                for tc in self.sample_cases
            ],
            "duplicate_detected": self.duplicate_detected,
        }


def _slugify(value: str) -> str:
    slug = _SLUG_RE.sub("-", value.lower()).strip("-")
    return (slug[:64] or "imported-problem")


def normalize_competitive_companion_payload(
    payload: Dict[str, Any],
    existing_fingerprints: Optional[set[str]] = None,
) -> NormalizedImportedProblem:
    """Validate and normalize a Competitive Companion JSON payload.

    - Strictly enforces payload size, test count, and field bounds.
    - Rejects non-HTTP(S) URLs to prevent javascript:/data:/file: injection.
    - Computes a stable SHA-256 fingerprint for duplicate/re-import detection.
    - Performs zero outbound network calls or HTML scraping.
    """
    if not isinstance(payload, dict):
        raise CompetitiveCompanionValidationError("Payload must be a JSON object")

    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise CompetitiveCompanionValidationError(
            f"Payload exceeds maximum allowed size ({MAX_PAYLOAD_BYTES} bytes)"
        )

    raw_name = payload.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise CompetitiveCompanionValidationError("Missing or empty problem 'name'")
    title = raw_name.strip()[:MAX_TITLE_LENGTH]

    raw_group = payload.get("group", "External Import")
    source_group = (
        raw_group.strip()[:MAX_GROUP_LENGTH]
        if isinstance(raw_group, str) and raw_group.strip()
        else "External Import"
    )

    raw_url = payload.get("url")
    source_url: Optional[str] = None
    if raw_url is not None:
        if not isinstance(raw_url, str):
            raise CompetitiveCompanionValidationError("'url' must be a string when provided")
        candidate_url = raw_url.strip()
        if candidate_url:
            if len(candidate_url) > MAX_URL_LENGTH:
                raise CompetitiveCompanionValidationError("'url' exceeds maximum length")
            if not (
                candidate_url.startswith("https://") or candidate_url.startswith("http://")
            ):
                raise CompetitiveCompanionValidationError(
                    "'url' must use http:// or https:// scheme"
                )
            source_url = candidate_url

    raw_time_limit = payload.get("timeLimit", 1000)
    if not isinstance(raw_time_limit, (int, float)) or isinstance(raw_time_limit, bool):
        raise CompetitiveCompanionValidationError("'timeLimit' must be numeric")
    time_limit_ms = max(100, min(int(raw_time_limit), 10_000))

    raw_memory_limit = payload.get("memoryLimit", 256)
    if not isinstance(raw_memory_limit, (int, float)) or isinstance(raw_memory_limit, bool):
        raise CompetitiveCompanionValidationError("'memoryLimit' must be numeric")
    memory_limit_mb = max(16, min(int(raw_memory_limit), 1024))

    raw_tests = payload.get("tests", [])
    if not isinstance(raw_tests, list):
        raise CompetitiveCompanionValidationError("'tests' must be a list")
    if len(raw_tests) > MAX_SAMPLE_TESTS:
        raise CompetitiveCompanionValidationError(
            f"Too many sample tests ({len(raw_tests)} > {MAX_SAMPLE_TESTS})"
        )

    samples: List[NormalizedSampleCase] = []
    for idx, item in enumerate(raw_tests):
        if not isinstance(item, dict):
            raise CompetitiveCompanionValidationError(f"Sample test #{idx + 1} must be an object")
        inp = item.get("input")
        out = item.get("output")
        if not isinstance(inp, str) or not isinstance(out, str):
            raise CompetitiveCompanionValidationError(
                f"Sample test #{idx + 1} must contain string 'input' and 'output'"
            )
        if len(inp) > MAX_SAMPLE_IO_CHARS or len(out) > MAX_SAMPLE_IO_CHARS:
            raise CompetitiveCompanionValidationError(
                f"Sample test #{idx + 1} exceeds {MAX_SAMPLE_IO_CHARS} characters"
            )
        samples.append(NormalizedSampleCase(input_data=inp, output_data=out))

    canonical_basis = json.dumps(
        {
            "title": title.lower(),
            "source_group": source_group.lower(),
            "source_url": source_url or "",
            "samples": [{"i": s.input_data, "o": s.output_data} for s in samples],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    fingerprint = hashlib.sha256(canonical_basis.encode("utf-8")).hexdigest()[:24]
    duplicate = bool(existing_fingerprints and fingerprint in existing_fingerprints)

    return NormalizedImportedProblem(
        import_fingerprint=fingerprint,
        suggested_slug=_slugify(title),
        title=title,
        source_group=source_group,
        source_url=source_url,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        sample_cases=samples,
        duplicate_detected=duplicate,
    )


class CompetitiveCompanionConnector:
    """Connector reporting Competitive Companion import readiness."""

    integration_id = "competitive_companion"
    display_name = "Competitive Companion Import"
    category = "competitive_programming"

    def get_status(self) -> IntegrationStatus:
        return IntegrationStatus(
            integration_id=self.integration_id,
            display_name=self.display_name,
            category=self.category,
            readiness=IntegrationReadiness.READY,
            enabled=True,
            summary="Structured JSON problem/sample import active (zero scraping).",
            capabilities=[
                "structured_json_import",
                "sample_case_validation",
                "duplicate_fingerprint_detection",
            ],
            missing_configuration=[],
        )
