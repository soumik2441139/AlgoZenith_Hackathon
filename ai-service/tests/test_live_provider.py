"""Opt-in live AI provider test (skipped by default to avoid unexpected paid API calls)."""

from __future__ import annotations

import asyncio
import os
import unittest

from app.config import Settings
from app.intelligence import IntelligencePipeline
from app.schemas import AnalyzeRequest
from fixtures.benchmarks import candidate_zero_init_max, problem_max_element


@unittest.skipUnless(
    os.environ.get("RUN_LIVE_PROVIDER_TESTS") == "1",
    "Live provider tests require RUN_LIVE_PROVIDER_TESTS=1 and configured provider credentials.",
)
class TestLiveProvider(unittest.TestCase):
    def test_live_analyze_smoke(self) -> None:
        settings = Settings(AI_ENABLED=True, USE_MOCK_AI=False)
        if not settings.has_credentials():
            self.skipTest("No live AI provider credentials configured.")
        pipeline = IntelligencePipeline(settings=settings)
        req = AnalyzeRequest(
            request_id="req-live-smoke-1",
            problem=problem_max_element(),
            candidate=candidate_zero_init_max(),
        )
        res = asyncio.run(pipeline.analyze(req))
        self.assertIn(res.analysis_source.value, {"hybrid", "ai_assisted"})
        self.assertTrue(len(res.strategies) >= 1)


if __name__ == "__main__":
    unittest.main()
