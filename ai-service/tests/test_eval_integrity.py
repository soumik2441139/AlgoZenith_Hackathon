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
        report = asyncio.run(run_evaluation(mode="llm_only", provider=None))
        curated = report["curated_blind"]
        self.assertEqual(curated["llm_completed_cases"], 0)
        self.assertEqual(curated["llm_unavailable_cases"], curated["sample_size"])
        # Must report explicit None (unavailable) rather than fabricating 1.0
        self.assertIsNone(curated["precision"])
        self.assertIsNone(curated["recall"])

    def test_leakage_ablation_and_held_out_evaluation_run_cleanly(self) -> None:
        report = asyncio.run(run_evaluation(mode="leakage_ablation"))
        self.assertIn("leakage_ablation", report)
        self.assertIn("held_out_blind", report)
        self.assertEqual(report["held_out_blind"]["sample_size"], 6)
        self.assertIsNone(report["verified_counterexample_discovery_rate"])


if __name__ == "__main__":
    unittest.main()
