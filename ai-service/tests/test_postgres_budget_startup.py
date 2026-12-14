"""Regression tests for H2: production AI startup selects PostgreSQL budget guard."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.security.budget import AIBudgetGuard
from app.security.postgres_budget import FailClosedBudgetGuard, PostgresAIBudgetGuard


class PostgresBudgetStartupTest(unittest.TestCase):
    def test_h2_startup_selects_postgres_guard_with_full_interface(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "ai_budget.db"
            cfg = Settings(
                AI_ENABLED=False,
                USE_MOCK_AI=False,
                AI_BUDGET_BACKEND="postgres",
                AI_BUDGET_DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
                AI_DAILY_REQUEST_LIMIT=5,
                AI_PER_USER_DAILY_LIMIT=2,
                AI_MONTHLY_BUDGET_USD=0.05,
            )
            app = create_app(settings=cfg)
            guard = app.state.pipeline.budget
            self.assertIsInstance(guard, PostgresAIBudgetGuard)

            # User-isolated cache interface works end-to-end
            guard.put_cached("user-a", "analyze", "k1", {"val": 1})
            self.assertEqual(guard.get_cached("user-a", "analyze", "k1"), {"val": 1})
            self.assertIsNone(guard.get_cached("user-b", "analyze", "k1"))

            # Reservation + idempotent settlement + duplicate rejection
            ok, reason, reserved, res_id = guard.reserve_live_call_with_id(
                "user-a", estimated_prompt_tokens=1000, estimated_completion_tokens=500, attempt_kind="primary"
            )
            self.assertTrue(ok)
            self.assertEqual(reason, "ok")
            self.assertIsNotNone(res_id)
            self.assertGreater(reserved, 0.0)
            self.assertTrue(
                guard.reconcile_reservation(
                    reservation_id=res_id, prompt_tokens=800, completion_tokens=200, billing_outcome="known"
                )
            )
            # Duplicate settlement must be rejected
            self.assertFalse(
                guard.reconcile_reservation(
                    reservation_id=res_id, prompt_tokens=800, completion_tokens=200, billing_outcome="known"
                )
            )

            # Unknown billing retains conservative reserved amount
            ok2, _, _, res_id2 = guard.reserve_live_call_with_id(
                "user-a", estimated_prompt_tokens=1000, estimated_completion_tokens=500, attempt_kind="retry"
            )
            self.assertTrue(ok2)
            self.assertIsNotNone(res_id2)
            self.assertTrue(guard.reconcile_reservation(reservation_id=res_id2, billing_outcome="unknown"))

            # Per-user daily limit (2) blocks 3rd call for user-a
            ok3, reason3, _, _ = guard.reserve_live_call_with_id(
                "user-a", estimated_prompt_tokens=100, estimated_completion_tokens=100
            )
            self.assertFalse(ok3)
            self.assertEqual(reason3, "per_user_daily_limit_reached")

            # Restart persistence: a brand new create_app against the same DB sees the persisted spend/counts
            app2 = create_app(settings=cfg)
            ok4, reason4, _, _ = app2.state.pipeline.budget.reserve_live_call_with_id(
                "user-a", estimated_prompt_tokens=100, estimated_completion_tokens=100
            )
            self.assertFalse(ok4)
            self.assertEqual(reason4, "per_user_daily_limit_reached")

            client = TestClient(app)
            resp = client.get("/health")
            self.assertEqual(resp.status_code, 200)
            guard._engine.dispose()
            app2.state.pipeline.budget._engine.dispose()

    def test_h2_postgres_backend_without_url_fails_closed(self) -> None:
        cfg = Settings(
            AI_ENABLED=False,
            USE_MOCK_AI=False,
            AI_BUDGET_BACKEND="postgres",
            AI_BUDGET_DATABASE_URL="",
        )
        app = create_app(settings=cfg)
        guard = app.state.pipeline.budget
        self.assertIsInstance(guard, FailClosedBudgetGuard)
        ok, reason, _, _ = guard.reserve_live_call_with_id(
            "u1", estimated_prompt_tokens=100, estimated_completion_tokens=100
        )
        self.assertFalse(ok)
        self.assertIn("AI_BUDGET_DATABASE_URL", reason)

    def test_h2_default_file_mode_preserves_existing_guard(self) -> None:
        cfg = Settings(AI_ENABLED=False, USE_MOCK_AI=False)
        app = create_app(settings=cfg)
        self.assertIsInstance(app.state.pipeline.budget, AIBudgetGuard)


if __name__ == "__main__":
    unittest.main()
