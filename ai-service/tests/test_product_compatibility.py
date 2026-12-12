"""Contract compatibility tests against Sagnik's backend and Raunak's validation-engine."""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

# Approved product strategy IDs from origin/raunak:validation-engine/STRATEGIES.md
RAUNAK_PRODUCT_STRATEGY_IDS = {
    "all-negative-values",
    "negative-values",
    "boundary-extrema",
    "single-element",
    "overflow-stress",
    "negative-balance",
    "negative-complements",
    "unsorted-permutation",
    "self-pair-trap",
    "duplicate-cluster",
    "zero-duplicate-prefix",
    "edge-indices",
    "prefix-base-case",
}

SAGNIK_MISTAKE_CATEGORIES = {
    "integer_overflow",
    "incorrect_initialization",
    "off_by_one_error",
    "missing_edge_cases",
    "invalid_sortedness_assumption",
    "incorrect_greedy_assumption",
    "duplicate_handling",
    "binary_search_boundary_error",
    "time_complexity_issue",
    "incorrect_base_case",
    "unclassified_failure",
}


class TestProductCompatibility(unittest.TestCase):
    def _client(self) -> TestClient:
        return TestClient(create_app(settings=Settings(AI_ENABLED=False, USE_MOCK_AI=False)))

    def test_sagnik_analyze_endpoint_and_raunak_strategy_ids(self) -> None:
        client = self._client()
        payload = {
            "problem_id": "max-element-negative",
            "statement": "Given an array A of N integers, return the maximum element.",
            "constraints": ["1 <= N <= 100000", "-10^9 <= A[i] <= 10^9"],
            "source_code": (
                "#include <iostream>\n"
                "int main(){int n,x,mx=0;std::cin>>n;while(n--){std::cin>>x;if(x>mx)mx=x;}std::cout<<mx;}\n"
            ),
            "mistake_history": [
                {"category": "incorrect_initialization", "problem_id": "max-element-negative", "recurrence_count": 2}
            ],
        }
        r = client.post("/api/v1/analyze", json=payload)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["schema_version"], "1.0.0")
        self.assertEqual(body["is_simulated"], False)
        self.assertGreaterEqual(len(body["suspected_weaknesses"]), 1)
        self.assertGreaterEqual(len(body["recommended_strategies"]), 1)

        # Verify every strategy ID is in Raunak's approved product registry, priority starts at 1, params == {}
        for idx, s in enumerate(body["recommended_strategies"], start=1):
            self.assertIn(s["strategy_id"], RAUNAK_PRODUCT_STRATEGY_IDS)
            self.assertEqual(s["priority"], idx)
            self.assertEqual(s["parameters"], {})
            if s["target_category"] is not None:
                self.assertIn(s["target_category"], SAGNIK_MISTAKE_CATEGORIES)

        self.assertEqual(body["recommended_strategies"][0]["strategy_id"], "all-negative-values")

    def test_sagnik_explain_endpoint_with_raunak_report_shape(self) -> None:
        client = self._client()
        payload = {
            "problem_id": "max-element-negative",
            "statement": "Return the maximum element.",
            "source_code": "int main(){int n,x,mx=0;...}",
            "validation_report": {
                "schema_version": "1.0.0",
                "verdict": "verified_failure_found",
                "tests_executed": 30,
                "tests_passed": 29,
                "tests_failed": 1,
                "tests_inconclusive": 0,
                "results": [
                    {
                        "test_id": "adv_1",
                        "input_data": "5\n-142 -58 -91 -12 -305",
                        "verdict": "fail",
                        "strategy_id": "all-negative-values",
                        "execution_status": "executed",
                        "expected_output": "-12",
                        "actual_output": "0",
                        "counterexample": {
                            "original_input": "5\n-142 -58 -91 -12 -305",
                            "reduced_input": "1\n-1",
                            "reduction_succeeded": True,
                            "reduction_attempts": 7,
                        },
                    }
                ],
                "is_simulated": False,
            },
        }
        r = client.post("/api/v1/explain", json=payload)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["schema_version"], "1.0.0")
        self.assertEqual(body["exposing_input"], "1\n-1")
        self.assertEqual(body["suggested_category"], "incorrect_initialization")
        self.assertEqual(len(body["progressive_hints"]), 3)
        self.assertEqual([h["level"] for h in body["progressive_hints"]], [1, 2, 3])
        self.assertEqual(body["verification_status"], "inferred_from_evidence")

    def test_standalone_accepts_both_1_0_and_1_0_0_schema_versions(self) -> None:
        from fixtures.benchmarks import candidate_zero_init_max, problem_max_element

        client = self._client()
        for ver in ("1.0", "1.0.0"):
            r = client.post(
                "/v1/analyze",
                json={
                    "schema_version": ver,
                    "request_id": f"req-ver-{ver}",
                    "problem": problem_max_element().model_dump(),
                    "candidate": candidate_zero_init_max().model_dump(),
                },
            )
            self.assertEqual(r.status_code, 200)

        r_bad = client.post(
            "/v1/analyze",
            json={
                "schema_version": "2.0.0",
                "request_id": "req-ver-bad",
                "problem": problem_max_element().model_dump(),
                "candidate": candidate_zero_init_max().model_dump(),
            },
        )
        self.assertEqual(r_bad.status_code, 422)

    def test_matches_raunak_machine_readable_strategy_compatibility_json(self) -> None:
        import json
        from pathlib import Path
        from app.api.product_adapter import KIND_TO_PRODUCT_STRATEGY

        spec_path = Path(__file__).resolve().parents[2] / "validation-engine" / "strategy-compatibility.v1.json"
        if not spec_path.exists():
            self.skipTest("validation-engine/strategy-compatibility.v1.json not present in standalone checkout.")
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        allowed = set(spec["strategy_ids"]) | set(spec["aliases"]["product"].keys())
        for kind, (prod_id, _, _) in KIND_TO_PRODUCT_STRATEGY.items():
            self.assertIn(prod_id, allowed, f"AI strategy '{kind}' -> '{prod_id}' is not in Raunak's spec.")


if __name__ == "__main__":
    unittest.main()
