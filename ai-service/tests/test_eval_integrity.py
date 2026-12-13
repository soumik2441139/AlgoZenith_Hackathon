"""Regression tests for C++ comment stripping, leakage elimination, and honest eval metrics."""

from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path

from evaluation.cpp_strip import sanitize_blind_problem, sanitize_blind_submission, strip_cpp_comments
from evaluation.run_eval import run_evaluation
from fixtures.benchmarks import candidate_zero_init_max, problem_max_element


class TestEvalIntegrity(unittest.TestCase):
    def test_cpp_comment_stripper_preserves_strings_raw_strings_and_chars(self) -> None:
        src = (
            '#include <iostream>\n'
            'int/*sep*/main() {\n'
            '  const char* url = "https://example.com /* not a comment */ \\"still\\""; // BUG: strip me\n'
            '  const char* raw = R"tag(// inside raw /* also preserved */)tag"; /* block\n'
            '     multiline comment */\n'
            "  char c1 = '/'; char c2 = '\\'';\n"
            '  std::cout << url << raw << c1 << c2;\n'
            '}\n'
        )
        cleaned = strip_cpp_comments(src)
        self.assertIn('int main()', cleaned)
        self.assertIn('"https://example.com /* not a comment */ \\"still\\""', cleaned)
        self.assertIn('R"tag(// inside raw /* also preserved */)tag"', cleaned)
        self.assertIn("char c1 = '/'; char c2 = '\\'';", cleaned)
        self.assertNotIn("BUG: strip me", cleaned)
        self.assertNotIn("multiline comment", cleaned)

    def test_blind_sanitization_does_not_mutate_original_source(self) -> None:
        prob = problem_max_element()
        sub = candidate_zero_init_max().model_copy(update={"source": "int m = 0; // BUG: leak\n"})
        orig_source = sub.source

        blind_p = sanitize_blind_problem(prob, "eval-prob-01")
        blind_s = sanitize_blind_submission(
            sub, opaque_problem_id="eval-prob-01", opaque_submission_id="eval-sub-01", strip_comments=True
        )
        self.assertEqual(sub.source, orig_source)  # Original execution source untouched
        self.assertEqual(blind_p.problem_id, "eval-prob-01")
        self.assertEqual(blind_p.tags, [])
        self.assertNotIn("BUG: leak", blind_s.source)

    def test_shared_catalog_flawed_candidates_have_no_bug_comments(self) -> None:
        catalog_path = Path(__file__).resolve().parents[2] / "fixtures" / "problems.json"
        if not catalog_path.is_file():
            self.skipTest("Shared catalog outside standalone ai-service checkout")
        problems = json.loads(catalog_path.read_text(encoding="utf-8"))
        for p in problems:
            self.assertNotIn("// BUG", p["flawed_candidate"], p["problem_id"])
            self.assertIn("flawed_candidate_annotated", p, p["problem_id"])

    def test_llm_only_mode_never_counts_deterministic_fallback_as_llm_success(self) -> None:
        from unittest import mock
        import os

        # Guarantee no configured paid provider env var can accidentally be invoked
        with mock.patch.dict(
            os.environ,
            {"AI_API_KEY": "", "OPENAI_API_KEY": "", "GROQ_API_KEY": "", "GEMINI_API_KEY": ""},
            clear=False,
        ):
            report = asyncio.run(run_evaluation(mode="llm_only", provider=None, allow_env_credentials=False))
        curated = report["curated_blind"]
        self.assertEqual(curated["llm_completed_cases"], 0)
        self.assertEqual(curated["llm_unavailable_cases"], curated["sample_size"])
        # Must report explicit None (unavailable) rather than fabricating 1.0
        self.assertIsNone(curated["precision"])
        self.assertIsNone(curated["recall"])

    def test_llm_only_uses_trusted_origin_not_id_prefix_and_is_not_shadowed_by_deterministic(self) -> None:
        from app.providers.base import BaseAIProvider, ProviderResult

        class _ArbitraryIdProvider(BaseAIProvider):
            @property
            def provider_name(self) -> str:
                return "openai"

            @property
            def model_name(self) -> str:
                return "gpt-4o-mini"

            def is_available(self) -> bool:
                return True

            async def generate_json(self, messages, task_name, max_output_tokens=None):
                # Deliberately emit an assumption_id that does NOT start with "ai-"
                return ProviderResult(
                    provider="openai",
                    model="gpt-4o-mini",
                    parsed_json={
                        "assumptions": [
                            {
                                "assumption_id": "custom-non-prefix-1",
                                "mistake_category": "incorrect_initialization",
                                "description": "Zero initialization fails on all-negative arrays.",
                                "suggested_strategy_kind": "array.negative_only",
                            }
                        ],
                        "strategies": [],
                    },
                    token_usage={"prompt_tokens": 50, "completion_tokens": 30},
                )

        report = asyncio.run(run_evaluation(mode="llm_only", provider=_ArbitraryIdProvider()))
        curated = report["curated_blind"]
        self.assertEqual(curated["llm_completed_cases"], curated["sample_size"])
        # Even though deterministic detector ALSO detects max_zero_init AND assumption_id has no "ai-" prefix,
        # trusted internal origin=="ai" must score TP >= 1!
        self.assertGreaterEqual(curated["counts"]["tp"], 1)

    def test_leakage_ablation_and_held_out_evaluation_run_cleanly(self) -> None:
        report = asyncio.run(run_evaluation(mode="leakage_ablation"))
        self.assertIn("leakage_ablation", report)
        self.assertIn("held_out_blind", report)
        self.assertEqual(report["held_out_blind"]["sample_size"], 10)
        self.assertIsNone(report["verified_counterexample_discovery_rate"])
        # Deterministic input filter must NOT be reported as live LLM prompt-injection robustness
        self.assertTrue(report["deterministic_input_filter_pass"])
        self.assertFalse(report["live_llm_prompt_injection_tested"])
        self.assertIsNone(report["prompt_injection_resistance_pass"])

    def test_product_explain_invokes_pipeline_and_marks_hypothesis_unverified(self) -> None:
        from fastapi.testclient import TestClient
        from app.config import Settings
        from app.main import create_app
        from app.providers.base import BaseAIProvider, ProviderResult

        class _ExplainProvider(BaseAIProvider):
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
                    provider="openai",
                    model="gpt-4o-mini",
                    parsed_json={
                        "inferred_root_cause": "Accumulator may remain at 0 for all-negative arrays.",
                        "investigation_guidance": "Trace mx initialization when all inputs are negative.",
                        "hints": [
                            {"level": 1, "text": "Check initial value before the loop."},
                            {"level": 2, "text": "Compare mx=0 against input -5."},
                            {"level": 3, "text": "Initialize from the first element or numeric minimum."},
                        ],
                    },
                    token_usage={"prompt_tokens": 120, "completion_tokens": 60},
                )

        provider = _ExplainProvider()
        app = create_app(settings=Settings(AI_PROVIDER="openai", AI_API_KEY="k", AI_ENABLED=True), provider=provider)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/explain",
            json={
                "problem_id": "max-element-negative",
                "statement": "Find maximum element in array.",
                "source_code": "int main(){int mx=0; return mx;}",
                "actor_id": "user_exp_1",
                "validation_report": {
                    "verdict": "verified_failure_found",
                    "tests_executed": 5,
                    "tests_failed": 1,
                    "is_simulated": False,
                    "results": [
                        {
                            "test_id": "t1",
                            "strategy_id": "all-negative-values",
                            "input_data": "1\n-5\n",
                            "expected_output": "-5",
                            "actual_output": "0",
                            "verdict": "fail",
                        }
                    ],
                },
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(provider.calls, 1)
        body = resp.json()
        self.assertEqual(body["data_source"], "ai_service")
        self.assertIn("not proof of root cause", body["inferred_assumption"].lower())


if __name__ == "__main__":
    unittest.main()
