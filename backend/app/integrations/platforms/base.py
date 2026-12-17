"""Unified Competitive Programming Platform Adapter interface and normalized problem model."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

from ..base import IntegrationReadiness, IntegrationStatus
from ..resilience import IntegrationPermanentError

MAX_STATEMENT_CHARS = 32_768
MAX_SAMPLE_CASES = 20
MAX_SAMPLE_IO_CHARS = 16_384
_SAFE_ID_RE = re.compile(r"[^a-z0-9_-]+")


@dataclass(frozen=True)
class PlatformCapabilities:
    """Explicit, honest declaration of what a competitive programming platform adapter supports."""

    platform_id: str
    display_name: str
    supports_problem_search: bool
    supports_direct_api_metadata: bool
    supports_direct_statement_fetch: bool
    supports_direct_sample_fetch: bool
    supports_competitive_companion_import: bool
    supports_manual_structured_import: bool
    requires_authentication: bool
    rate_limit_note: str
    data_restrictions: List[str] = field(default_factory=list)
    known_limitations: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "platform_id": self.platform_id,
            "display_name": self.display_name,
            "supports_problem_search": self.supports_problem_search,
            "supports_direct_api_metadata": self.supports_direct_api_metadata,
            "supports_direct_statement_fetch": self.supports_direct_statement_fetch,
            "supports_direct_sample_fetch": self.supports_direct_sample_fetch,
            "supports_competitive_companion_import": self.supports_competitive_companion_import,
            "supports_manual_structured_import": self.supports_manual_structured_import,
            "requires_authentication": self.requires_authentication,
            "rate_limit_note": self.rate_limit_note,
            "data_restrictions": list(self.data_restrictions),
            "known_limitations": list(self.known_limitations),
        }


@dataclass(frozen=True)
class NormalizedSampleTestCase:
    """Official sample testcase (explicitly distinguished from generated/hidden tests)."""

    input_data: str
    output_data: str
    explanation: str = "Official sample testcase (not hidden judge coverage)."
    source: str = "official_sample"


@dataclass(frozen=True)
class NormalizedExternalProblem:
    """Platform-independent normalized external problem contract."""

    platform: str
    external_problem_id: str
    original_url: Optional[str]
    title: str
    statement: str
    input_format: str
    output_format: str
    constraints: List[str]
    sample_cases: List[NormalizedSampleTestCase]
    tags: List[str] = field(default_factory=list)
    difficulty: Optional[str] = None
    contest_metadata: Dict[str, Any] = field(default_factory=dict)
    source_attribution: str = ""
    time_limit_ms: int = 1000
    memory_limit_mb: int = 256
    imported_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def compute_internal_problem_id(self, profile_id: str) -> str:
        """Deterministic, collision-resistant internal Problem ID scoped per actor."""
        raw = f"{profile_id}:{self.platform}:{self.external_problem_id}"
        short_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        prefix = _SAFE_ID_RE.sub("-", f"ext-{self.platform}-{self.external_problem_id}".lower()).strip("-")
        return f"{prefix[:58]}-{short_hash}"[:80]

    def compute_fingerprint(self) -> str:
        basis = json.dumps(
            {
                "platform": self.platform,
                "external_problem_id": self.external_problem_id,
                "title": self.title,
                "statement": self.statement,
                "constraints": self.constraints,
                "samples": [{"i": s.input_data, "o": s.output_data} for s in self.sample_cases],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]

    def validate_bounds(self) -> None:
        if not self.platform or not self.external_problem_id:
            raise IntegrationPermanentError("Platform and external_problem_id are required.")
        if not self.title.strip():
            raise IntegrationPermanentError("Problem title must not be empty.")
        if len(self.statement) > MAX_STATEMENT_CHARS:
            raise IntegrationPermanentError(f"Problem statement exceeds {MAX_STATEMENT_CHARS} characters.")
        if self.original_url and not (
            self.original_url.startswith("https://") or self.original_url.startswith("http://")
        ):
            raise IntegrationPermanentError("original_url must use http:// or https://.")
        if len(self.sample_cases) > MAX_SAMPLE_CASES:
            raise IntegrationPermanentError(f"Sample count exceeds {MAX_SAMPLE_CASES}.")
        for idx, tc in enumerate(self.sample_cases):
            if len(tc.input_data) > MAX_SAMPLE_IO_CHARS or len(tc.output_data) > MAX_SAMPLE_IO_CHARS:
                raise IntegrationPermanentError(f"Sample #{idx + 1} exceeds {MAX_SAMPLE_IO_CHARS} characters.")


@runtime_checkable
class PlatformAdapter(Protocol):
    """Common contract for all competitive programming platform adapters."""

    platform_id: str
    display_name: str

    def get_capabilities(self) -> PlatformCapabilities: ...

    def get_status(self) -> IntegrationStatus: ...

    def parse_url(self, url: str) -> Optional[Dict[str, str]]:
        """Parse a supported problem URL into canonical identifiers, or return None."""
        ...

    def normalize_import(self, payload: Dict[str, Any]) -> NormalizedExternalProblem:
        """Validate and normalize a platform payload (API or user-driven) into NormalizedExternalProblem."""
        ...


class PlatformAdapterRegistry:
    """Pluggable registry of competitive programming platform adapters."""

    def __init__(self) -> None:
        self._adapters: Dict[str, PlatformAdapter] = {}

    def register(self, adapter: PlatformAdapter) -> None:
        pid = adapter.platform_id.strip().lower()
        if pid in self._adapters:
            raise ValueError(f"Duplicate platform adapter: {pid}")
        self._adapters[pid] = adapter

    def get(self, platform_id: str) -> PlatformAdapter:
        pid = platform_id.strip().lower()
        if pid not in self._adapters:
            raise IntegrationPermanentError(
                f"Unsupported platform '{platform_id}'. Available: {sorted(self._adapters)}"
            )
        return self._adapters[pid]

    def resolve_by_url(self, url: str) -> tuple[PlatformAdapter, Dict[str, str]] | None:
        for adapter in self._adapters.values():
            parsed = adapter.parse_url(url)
            if parsed is not None:
                return adapter, parsed
        return None

    def list_capabilities(self) -> List[Dict[str, Any]]:
        return [a.get_capabilities().as_dict() for a in self._adapters.values()]

    def list_statuses(self) -> List[Dict[str, Any]]:
        return [a.get_status().as_dict() for a in self._adapters.values()]


def build_default_status(
    *,
    platform_id: str,
    display_name: str,
    readiness: IntegrationReadiness,
    summary: str,
    capabilities: List[str],
    missing_configuration: Optional[List[str]] = None,
) -> IntegrationStatus:
    return IntegrationStatus(
        integration_id=f"platform_{platform_id}",
        display_name=display_name,
        category="competitive_programming",
        readiness=readiness,
        enabled=True,
        summary=summary,
        capabilities=capabilities,
        missing_configuration=missing_configuration or [],
    )
