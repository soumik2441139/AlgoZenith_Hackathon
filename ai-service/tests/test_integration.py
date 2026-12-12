"""Integration tests for FastAPI endpoints, mock mode, fallback mode, and provider failures."""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers import BaseAIProvider, ProviderError, ProviderErrorKind, ProviderResult
from fixtures.benchmarks import (
    candidate_overflow_sum,
    candidate_zero_init_max,
    mistake_history_overflow,
    problem_array_sum,
    problem_max_element,
    report_max_negative_mismatch,
)


class _TimeoutProvider(BaseAIProvider):
    @property
    def provider_name(self) -> str:
        return "failing-test"

    @property
    def model_name(self) -> str:
        return "test-timeout"

    def is_available(self) -> bool:
        return True

    async def generate_json(self, messages, task_name, max_output_tokens=None) -> ProviderResult:
        raise ProviderError(ProviderErrorKind.TIMEOUT, "Simulated timeout", retryable=True)


class _BadStrategyProvider(BaseAIProvider):
    @property
    def provider_name(self) -> str:
        return "bad-strat-test"

    @property
    def model_name(self) -> str:
        return "test-model"

    def is_available(self) -> bool:
        return True

    async def generate_json(self, messages, task_name, max_output_tokens=None) -> ProviderResult:
        return ProviderResult(
            provider=self.provider_name,
            model=self.model_name,
            parsed_json={
                "assumptions": [],
                "wrong_approaches": [],
                "strategies": [
                    {
                        "strategy_id": "evil-1",
                        "kind": "shell.exec_arbitrary",
                        "rationale": "Unsupported strategy",
                        "parameters": {"cmd": "rm -rf /"},
                        "priority": 100,
                    }
                ],
            },
        )


class TestAPIIntegration(unittest.TestCase):
    def _fallback_client(self) -> TestClient:
        cfg = Settings(AI_ENABLED=False, USE_MOCK_AI=False)
        return TestClient(create_app(settings=cfg))

    def _mock_client(self) -> TestClient:
        cfg = Settings(AI_ENABLED=True, USE_MOCK_AI=True)
        return TestClient(create_app(settings=cfg))

    def test_health_and_capabilities(self) -> None:
        client = self._fallback_client()
        h = client.get("/health")
        self.assertEqual(h.status_code, 200)
        hdata = h.json()
        self.assertEqual(hdata["status"], "ok")
        self.assertEqual(hdata["provider_mode"], "fallback")
        self.assertTrue(hdata["fallback_available"])

        c = client.get("/capabilities")
        self.assertEqual(c.status_code, 200)
        cdata = c.json()
        self.assertIn("cpp17", cdata["supported_languages"])
        self.assertGreaterEqual(len(cdata["supported_strategies"]), 10)

    def test_analyze_fallback_and_mock_modes(self) -> None:
        payload = {
            "schema_version": "1.0",
            "request_id": "req-int-001",
            "problem": problem_max_element().model_dump(),
            "candidate": candidate_zero_init_max().model_dump(),
            "relevant_mistakes": [],
        }

        r_fb = self._fallback_client().post("/v1/analyze", json=payload)
        self.assertEqual(r_fb.status_code, 200)
        body_fb = r_fb.json()
        self.assertEqual(body_fb["status"], "fallback_used")
        self.assertEqual(body_fb["analysis_source"], "rule_based")
        self.assertTrue(any(s["kind"] == "array.negative_only" for s in body_fb["strategies"]))

        r_mock = self._mock_client().post("/v1/analyze", json=payload)
        self.assertEqual(r_mock.status_code, 200)
        body_mock = r_mock.json()
        self.assertEqual(body_mock["analysis_source"], "mock")
        self.assertEqual(body_mock["provider"], "mock")

    def test_explain_and_hints_endpoints(self) -> None:
        payload = {
            "schema_version": "1.0",
            "request_id": "req-exp-001",
            "problem": problem_max_element().model_dump(),
            "candidate": candidate_zero_init_max().model_dump(),
            "validation_report": report_max_negative_mismatch().model_dump(),
        }
        r = self._fallback_client().post("/v1/explain", json=payload)
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(len(data["explanations"]), 1)
        self.assertEqual(len(data["explanations"][0]["hints"]), 3)

        r_hints = self._fallback_client().post(
            "/v1/hints",
            json={**payload, "current_hint_level": 2, "return_all_levels": False},
        )
        self.assertEqual(r_hints.status_code, 200)
        self.assertEqual(len(r_hints.json()["hints"]), 2)

    def test_model_wrong_approaches_and_prioritize(self) -> None:
        client = self._fallback_client()
        r = client.post(
            "/v1/model-wrong-approaches",
            json={
                "schema_version": "1.0",
                "request_id": "req-wa-001",
                "problem": problem_array_sum().model_dump(),
                "max_approaches": 4,
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertGreaterEqual(len(r.json()["wrong_approaches"]), 2)

        r_p = client.post(
            "/v1/prioritize-strategies",
            json={
                "schema_version": "1.0",
                "request_id": "req-pri-001",
                "problem": problem_array_sum().model_dump(),
                "submission_id": candidate_overflow_sum().submission_id,
                "candidate_strategies": [
                    {"strategy_id": "s1", "kind": "array.min_size", "rationale": "min", "priority": 60},
                    {"strategy_id": "s2", "kind": "array.overflow_sum", "rationale": "ovf", "priority": 60},
                ],
                "relevant_mistakes": [m.model_dump() for m in mistake_history_overflow()],
            },
        )
        self.assertEqual(r_p.status_code, 200)
        strats = r_p.json()["strategies"]
        self.assertEqual(strats[0]["kind"], "array.overflow_sum")

    def test_provider_timeout_triggers_graceful_fallback(self) -> None:
        cfg = Settings(AI_ENABLED=True, USE_MOCK_AI=False)
        client = TestClient(create_app(settings=cfg, provider=_TimeoutProvider()))
        r = client.post(
            "/v1/analyze",
            json={
                "schema_version": "1.0",
                "request_id": "req-to-001",
                "problem": problem_max_element().model_dump(),
                "candidate": candidate_zero_init_max().model_dump(),
            },
        )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["status"], "fallback_used")
        self.assertEqual(body["analysis_source"], "rule_based")
        self.assertTrue(len(body["strategies"]) >= 1)

    def test_unsupported_ai_strategy_is_rejected(self) -> None:
        cfg = Settings(AI_ENABLED=True, USE_MOCK_AI=False)
        client = TestClient(create_app(settings=cfg, provider=_BadStrategyProvider()))
        r = client.post(
            "/v1/analyze",
            json={
                "schema_version": "1.0",
                "request_id": "req-bad-001",
                "problem": problem_max_element().model_dump(),
                "candidate": candidate_zero_init_max().model_dump(),
            },
        )
        self.assertEqual(r.status_code, 200)
        kinds = [s["kind"] for s in r.json()["strategies"]]
        self.assertNotIn("shell.exec_arbitrary", kinds)


if __name__ == "__main__":
    unittest.main()
