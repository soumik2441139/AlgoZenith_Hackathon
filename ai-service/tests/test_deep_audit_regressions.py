"""Regression tests for AI Service deep logic & cost-control audit findings."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from app.api.product_adapter import _constraints_to_input_schema
from app.config import Settings
from fixtures.benchmarks import report_max_negative_mismatch
from app.intelligence.pipeline import IntelligencePipeline
from app.providers.base import BaseAIProvider, ProviderResult
from app.schemas import (
    Counterexample,
    FailureKind,
    ProblemSpec,
    ResourceLimits,
    Submission,
    ValidationReport,
    Verdict as ValidationVerdict,
)
from app.schemas.requests_responses import AnalyzeRequest, ExplainRequest


class _CountingLiveProvider(BaseAIProvider):
    def __init__(self) -> None:
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "openai"

    @property
    def model_name(self) -> str:
        return "gpt-4o-mini"

    def is_available(self) -> bool:
        return True

    async def generate_json(self, messages, task_name, max_output_tokens=None):
        self.calls += 1
        return ProviderResult(
            provider=self.provider_name,
            model=self.model_name,
            parsed_json={},
            token_usage={"prompt_tokens": 100, "completion_tokens": 50},
        )


def _sample_problem() -> ProblemSpec:
    return ProblemSpec(
        problem_id="max-element-negative",
        revision="1",
        title="Max Element",
        statement="Find max element",
        input_format="n and array",
        output_format="single int",
        parser_id="array.v1",
        validator_id="max.v1",
        input_schema={
            "type": "object",
            "required": ["n", "values"],
            "properties": {
                "n": {"type": "integer", "minimum": 1, "maximum": 100000},
                "values": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 100000,
                    "items": {"type": "integer", "minimum": -1000000000, "maximum": 1000000000},
                },
            },
        },
        limits=ResourceLimits(time_ms=1000, memory_mb=256, output_bytes=65536),
    )


class DeepAuditAIServiceTests(unittest.TestCase):
    def test_actor_scoped_cache_and_quota_isolation(self) -> None:
        """Findings #1, #2, #22: Quotas and cache must be isolated by actor_id (not submission_id)."""
        with tempfile.TemporaryDirectory() as tmp:
            state_path = str(Path(tmp) / "budget.json")
            cfg = Settings(
                AI_PROVIDER="openai",
                AI_API_KEY="test-key",
                AI_PER_USER_DAILY_LIMIT=1,
                AI_MAX_RETRIES=1,
            )
            provider = _CountingLiveProvider()
            pipeline = IntelligencePipeline(provider=provider, settings=cfg)

            sub = Submission(
                submission_id="prod-sub-max-element-negative",
                problem_id="max-element-negative",
                source="int main(){int mx=0; return mx;}",
            )
            req_alice = AnalyzeRequest(
                request_id="req-alice-1",
                problem=_sample_problem(),
                candidate=sub,
                actor_id="user_alice",
            )
            req_bob = AnalyzeRequest(
                request_id="req-bob-1",
                problem=_sample_problem(),
                candidate=sub,
                actor_id="user_bob",
            )

            res_alice = asyncio.run(pipeline.analyze(req_alice))
            calls_after_alice = provider.calls
            self.assertEqual(calls_after_alice, 1)
            self.assertEqual(res_alice.provider, "openai")

            # Same submission_id & source from Alice hits Alice's cache (0 new provider calls).
            asyncio.run(pipeline.analyze(req_alice))
            self.assertEqual(provider.calls, calls_after_alice)

            # Bob sending the exact same submission_id & source MUST NOT receive Alice's cached entry!
            asyncio.run(pipeline.analyze(req_bob))
            self.assertEqual(provider.calls, calls_after_alice + 1)

            # Second distinct request from Alice must be blocked because her daily quota (1) is exhausted.
            sub2 = Submission(
                submission_id="prod-sub-max-element-negative",
                problem_id="max-element-negative",
                source="int main(){int mx=0; int y=1; return mx+y;}",
            )
            req_alice_2 = AnalyzeRequest(
                request_id="req-alice-2",
                problem=_sample_problem(),
                candidate=sub2,
                actor_id="user_alice",
            )
            res_alice_2 = asyncio.run(pipeline.analyze(req_alice_2))
            self.assertEqual(res_alice_2.provider, "deterministic")
            self.assertEqual(provider.calls, calls_after_alice + 1)

    def test_explain_enforces_budget_reservation(self) -> None:
        """Finding #4: explain() must enforce budget reservation before calling external LLM."""
        with tempfile.TemporaryDirectory() as tmp:
            state_path = str(Path(tmp) / "budget.json")
            cfg = Settings(
                AI_PROVIDER="openai",
                AI_API_KEY="test-key",
                AI_PER_USER_DAILY_LIMIT=1,
                AI_MAX_RETRIES=0,
            )
            provider = _CountingLiveProvider()
            pipeline = IntelligencePipeline(provider=provider, settings=cfg)

            # Exhaust actor's daily quota upfront
            allowed, _, _ = pipeline._budget.reserve_live_call(
                "user_exhausted",
                estimated_prompt_tokens=800,
                estimated_completion_tokens=400,
            )
            self.assertTrue(allowed)

            req = ExplainRequest(
                request_id="req-exp-1",
                problem=_sample_problem(),
                candidate=Submission(submission_id="sub-1", problem_id="max-element-negative", source="int main(){}"),
                validation_report=report_max_negative_mismatch(),
                actor_id="user_exhausted",
            )
            res = asyncio.run(pipeline.explain(req))
            self.assertEqual(provider.calls, 0)
            self.assertEqual(res.provider, "deterministic")
            self.assertTrue(any("cost control" in w.lower() or "quota" in w.lower() for w in res.warnings))

    def test_product_adapter_uses_formal_schema_and_includes_target(self) -> None:
        """Findings #6, #7: Product adapter must consume formal_schema and include target property."""
        schema = _constraints_to_input_schema(
            problem_id="binary-search-boundary",
            statement="Find first occurrence of target",
            constraints=["1 <= N <= 50"],  # deliberately different from authoritative formal_schema
            formal_schema={
                "type": "sorted_array_and_target",
                "n_min": 1,
                "n_max": 200000,
                "val_min": -1000000000,
                "val_max": 1000000000,
                "target_min": -500,
                "target_max": 500,
                "sorted": True,
                "distinct": False,
            },
        )
        self.assertIn("target", schema["required"])
        self.assertIn("target", schema["properties"])
        self.assertEqual(schema["properties"]["target"]["minimum"], -500)
        self.assertEqual(schema["properties"]["target"]["maximum"], 500)
        self.assertEqual(schema["properties"]["n"]["maximum"], 200000)
        self.assertTrue(schema["properties"]["values"]["x-sorted"])


if __name__ == "__main__":
    unittest.main()
