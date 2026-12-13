"""Tests for AI API budget controls, quotas, and strictly user-isolated caching."""

from __future__ import annotations

import unittest

from app.security.budget import AIBudgetGuard, estimate_cost_usd


class TestAIBudgetControls(unittest.TestCase):
    def test_monthly_budget_and_daily_quotas_trigger_fallback_gracefully(self) -> None:
        guard = AIBudgetGuard(
            daily_request_limit=5,
            per_user_daily_limit=2,
            monthly_budget_usd=0.001,
            cache_max_entries=16,
        )
        ok, reason = guard.allow_live_call("user_a")
        self.assertTrue(ok)
        self.assertIsNone(reason)

        # Two calls for user_a exhaust per-user daily quota
        guard.record_usage(user_scope="user_a", prompt_tokens=100, completion_tokens=50)
        guard.record_usage(user_scope="user_a", prompt_tokens=100, completion_tokens=50)
        ok_a, reason_a = guard.allow_live_call("user_a")
        self.assertFalse(ok_a)
        self.assertEqual(reason_a, "per_user_daily_quota_exhausted")

        # user_b is still allowed until monthly USD budget is exhausted
        ok_b, _ = guard.allow_live_call("user_b")
        self.assertTrue(ok_b)
        guard.record_usage(user_scope="user_b", prompt_tokens=2000, completion_tokens=1000)
        ok_b2, reason_b2 = guard.allow_live_call("user_b")
        self.assertFalse(ok_b2)
        self.assertEqual(reason_b2, "monthly_budget_exhausted")

    def test_cache_is_strictly_user_isolated(self) -> None:
        guard = AIBudgetGuard(cache_max_entries=8)
        code = "int main(){return 0;}"
        guard.put_cached("user_a", "max-element-negative", code, {"owner": "user_a"})

        self.assertEqual(guard.get_cached("user_a", "max-element-negative", code), {"owner": "user_a"})
        # User B MUST NEVER receive User A's cached analysis
        self.assertIsNone(guard.get_cached("user_b", "max-element-negative", code))
        self.assertIsNone(guard.get_cached(None, "max-element-negative", code))

    def test_cost_estimator_is_positive_and_bounded(self) -> None:
        self.assertGreater(estimate_cost_usd(1000, 500), 0.0)
        self.assertEqual(estimate_cost_usd(0, 0), 0.0)


if __name__ == "__main__":
    unittest.main()
