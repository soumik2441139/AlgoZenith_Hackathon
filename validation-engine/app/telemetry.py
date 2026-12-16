"""Structured, privacy-safe performance telemetry for CodeDNA Performance V2.

Records local processing durations separately from remote sandbox infrastructure overhead
without logging user source code, credentials, or private test inputs.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any

_LOG = logging.getLogger(__name__)


def percentile(samples: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile (0..100) over a non-empty list of floats."""
    if not samples:
        return 0.0
    ordered = sorted(float(x) for x in samples)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    rank = (max(0.0, min(100.0, pct)) / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = min(len(ordered) - 1, lo + 1)
    frac = rank - lo
    return round(ordered[lo] + frac * (ordered[hi] - ordered[lo]), 4)


def summarize_latencies(samples: list[float]) -> dict[str, float]:
    """Return count, avg, p50, p95, min, max for latency samples in seconds."""
    if not samples:
        return {"count": 0.0, "avg_s": 0.0, "p50_s": 0.0, "p95_s": 0.0, "min_s": 0.0, "max_s": 0.0}
    vals = [float(x) for x in samples]
    return {
        "count": float(len(vals)),
        "avg_s": round(sum(vals) / len(vals), 4),
        "p50_s": percentile(vals, 50.0),
        "p95_s": percentile(vals, 95.0),
        "min_s": round(min(vals), 4),
        "max_s": round(max(vals), 4),
    }


@dataclass
class WorkflowTelemetry:
    """Per-workflow timing and resource-efficiency record (no sensitive payloads)."""

    mode: str  # programmer | problem_setter | minimize
    provider: str
    protocol_version: str = "1.0"
    validation_profile: str = "thorough"

    # Local processing metrics
    test_generation_s: float = 0.0
    comparison_s: float = 0.0
    minimization_s: float = 0.0
    ai_analysis_s: float = 0.0
    db_persistence_s: float = 0.0
    enqueue_latency_s: float = 0.0
    dispatch_latency_s: float = 0.0
    consumer_startup_s: float = 0.0

    # Remote / sandbox infrastructure metrics
    startup_s: float = 0.0
    compile_s: float = 0.0
    stdin_s: float = 0.0
    wait_s: float = 0.0
    read_s: float = 0.0
    execution_s: float = 0.0
    total_s: float = 0.0

    # Resource & correctness counters
    sandbox_invocations: int = 0
    compilation_count: int = 0
    tests_generated: int = 0
    tests_unique: int = 0
    tests_deduplicated: int = 0
    tests_executed: int = 0
    inconclusive_count: int = 0
    cleanup_failures: int = 0
    estimated_modal_usd: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    def add_sandbox_timings(self, timings: dict[str, float]) -> None:
        self.startup_s = round(self.startup_s + float(timings.get("startup_s", 0.0)), 4)
        self.compile_s = round(self.compile_s + float(timings.get("compile_s", 0.0)), 4)
        self.stdin_s = round(self.stdin_s + float(timings.get("stdin_s", 0.0)), 4)
        self.wait_s = round(self.wait_s + float(timings.get("wait_s", 0.0)), 4)
        self.read_s = round(self.read_s + float(timings.get("read_s", 0.0)), 4)
        self.execution_s = round(self.execution_s + float(timings.get("execution_s", 0.0)), 4)

    def tests_per_second(self) -> float:
        if self.total_s <= 0 or self.tests_executed <= 0:
            return 0.0
        return round(self.tests_executed / self.total_s, 3)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "mode": self.mode,
            "provider": self.provider,
            "protocol_version": self.protocol_version,
            "validation_profile": self.validation_profile,
            "local_s": {
                "test_generation_s": round(self.test_generation_s, 4),
                "comparison_s": round(self.comparison_s, 4),
                "minimization_s": round(self.minimization_s, 4),
                "ai_analysis_s": round(self.ai_analysis_s, 4),
                "db_persistence_s": round(self.db_persistence_s, 4),
            },
            "remote_s": {
                "enqueue_latency_s": round(self.enqueue_latency_s, 4),
                "dispatch_latency_s": round(self.dispatch_latency_s, 4),
                "consumer_startup_s": round(self.consumer_startup_s, 4),
                "startup_s": round(self.startup_s, 4),
                "compile_s": round(self.compile_s, 4),
                "stdin_s": round(self.stdin_s, 4),
                "wait_s": round(self.wait_s, 4),
                "read_s": round(self.read_s, 4),
                "execution_s": round(self.execution_s, 4),
            },
            "startup_s": round(self.startup_s, 4),
            "compile_s": round(self.compile_s, 4),
            "stdin_s": round(self.stdin_s, 4),
            "wait_s": round(self.wait_s, 4),
            "read_s": round(self.read_s, 4),
            "execution_s": round(self.execution_s, 4),
            "test_generation_s": round(self.test_generation_s, 4),
            "minimization_s": round(self.minimization_s, 4),
            "ai_analysis_s": round(self.ai_analysis_s, 4),
            "total_s": round(self.total_s, 4),
            "sandbox_invocations": self.sandbox_invocations,
            "compilation_count": self.compilation_count,
            "tests_generated": self.tests_generated,
            "tests_unique": self.tests_unique,
            "tests_deduplicated": self.tests_deduplicated,
            "tests_executed": self.tests_executed,
            "tests_per_second": self.tests_per_second(),
            "inconclusive_count": self.inconclusive_count,
            "cleanup_failures": self.cleanup_failures,
            "estimated_modal_usd": round(self.estimated_modal_usd, 6),
        }
        if self.extra:
            payload["extra"] = dict(self.extra)
        return payload

    def log_summary(self) -> None:
        _LOG.info(
            "codedna.telemetry mode=%s provider=%s proto=%s profile=%s total_s=%.3f "
            "startup_s=%.3f compile_s=%.3f exec_s=%.3f gen_s=%.3f min_s=%.3f "
            "sandboxes=%d compiles=%d executed=%d inconclusive=%d cleanup_failures=%d",
            self.mode,
            self.provider,
            self.protocol_version,
            self.validation_profile,
            self.total_s,
            self.startup_s,
            self.compile_s,
            self.execution_s,
            self.test_generation_s,
            self.minimization_s,
            self.sandbox_invocations,
            self.compilation_count,
            self.tests_executed,
            self.inconclusive_count,
            self.cleanup_failures,
        )
