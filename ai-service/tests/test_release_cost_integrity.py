"""Offline release regressions; transports are synthetic and never contact a provider."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.config import Settings
from app.intelligence.pipeline import IntelligencePipeline
from app.providers.openai_compat import OpenAICompatProvider
from app.schemas import AnalyzeRequest
from app.security.budget import AIBudgetGuard
from evaluation.run_eval import run_evaluation
from fixtures.benchmarks import candidate_zero_init_max, problem_max_element


class ReleaseCostIntegrityTests(unittest.TestCase):
    def test_offline_evaluation_cannot_construct_environment_provider(self):
        for provider, alias in (("openai", "OPENAI_API_KEY"), ("groq", "GROQ_API_KEY"),
                                ("gemini_compat", "GOOGLE_API_KEY"), ("ollama", "AI_API_KEY")):
            with self.subTest(provider=provider):
                with patch.dict(os.environ, {alias: "sentinel", "AI_PROVIDER": provider}):
                    with patch("app.intelligence.pipeline.create_provider", return_value=None) as factory:
                        report = asyncio.run(run_evaluation(mode="llm_only", allow_env_credentials=False))
                self.assertEqual(report["curated_blind"]["llm_completed_cases"], 0)
                self.assertTrue(all(not c.args[0].ai_enabled for c in factory.call_args_list))

    def test_durable_quota_denies_unwritable_or_corrupt_storage(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            blocker = root / "file"
            blocker.write_text("not a directory")
            corrupt = root / "corrupt.json"
            corrupt.write_text("{")
            for path in (blocker / "ledger.json", corrupt):
                guard = AIBudgetGuard(state_path=path)
                ok, reason, _ = guard.reserve_live_call("u")
                self.assertFalse(ok)
                self.assertEqual(reason, "budget_state_unavailable")

    def _run_transport(self, responses, budget, retries=0):
        calls = []
        def handler(request):
            calls.append(request)
            value = responses[len(calls) - 1]
            if isinstance(value, Exception):
                raise value
            return value
        async def run():
            cfg = Settings(_env_file=None, AI_API_KEY="sentinel", AI_ENABLED=True,
                           AI_MAX_RETRIES=retries, AI_MAX_OUTPUT_TOKENS=1500,
                           AI_MONTHLY_BUDGET_USD=budget)
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                pipeline = IntelligencePipeline(cfg, OpenAICompatProvider(cfg, http_client=client))
                result = await pipeline.analyze(AnalyzeRequest(
                    request_id="release-cost-1", actor_id="u", problem=problem_max_element(),
                    candidate=candidate_zero_init_max()))
                return result, pipeline.budget.snapshot()
        with patch.dict(os.environ, {"AI_BUDGET_STATE_PATH": ""}):
            result, snapshot = asyncio.run(run())
        return calls, result, snapshot

    def test_budget_below_one_configured_output_never_sends_request(self):
        calls, result, _ = self._run_transport([self.response("{}")], budget=0.001)
        self.assertEqual(len(calls), 0)
        self.assertEqual(result.analysis_source.value, "rule_based")

    @staticmethod
    def response(content, usage=None):
        body = {"choices": [{"message": {"content": content}}]}
        if usage is not None:
            body["usage"] = usage
        return httpx.Response(200, json=body)

    def test_repair_is_separately_reserved_and_missing_usage_retains_reservation(self):
        # A generous first-call allowance cannot fund a second max-sized call.
        calls, result, snapshot = self._run_transport(
            [self.response("invalid"), self.response("{}")], budget=0.0045)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result.analysis_source.value, "rule_based")
        self.assertGreater(snapshot["application_estimated_monthly_usd"], 0.001)

    def test_unknown_retry_spend_is_not_refunded_on_later_success(self):
        calls, _, snapshot = self._run_transport([
            httpx.ReadTimeout("synthetic timeout"),
            self.response("{}", {"prompt_tokens": 1, "completion_tokens": 1}),
        ], budget=1.0, retries=1)
        self.assertEqual(len(calls), 2)
        self.assertGreater(snapshot["application_estimated_monthly_usd"], 0.001)


if __name__ == "__main__":
    unittest.main()
