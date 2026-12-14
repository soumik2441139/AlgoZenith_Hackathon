"""AI Service transport regression verifying unique reservation IDs & conservative settlement on retries/repairs."""

from __future__ import annotations

import asyncio
import httpx

from app.config import Settings
from app.providers.openai_compat import OpenAICompatProvider


class _RecordingReservationGuard:
    """In-memory test double matching `PostgresBudgetGuardAdapter`'s exact reservation/settlement contract."""

    def __init__(self) -> None:
        self.reservations: list[dict] = []
        self.settlements: list[dict] = []
        self._seq = 0

    def reserve_live_call_with_id(
        self,
        user_scope: str | None = None,
        *,
        estimated_prompt_tokens: int = 800,
        estimated_completion_tokens: int = 600,
    ) -> tuple[bool, str | None, float, str | None]:
        self._seq += 1
        rid = f"res_test_{self._seq}"
        self.reservations.append({"reservation_id": rid, "user_scope": user_scope})
        return True, None, 0.01, rid

    def reconcile_reservation(
        self,
        *,
        reservation_id: str,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        billing_outcome: str = "confirmed",
    ) -> float:
        self.settlements.append(
            {
                "reservation_id": reservation_id,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "billing_outcome": billing_outcome,
            }
        )
        return 0.001 if billing_outcome == "confirmed" else 0.01


def test_openai_compat_transport_reserves_and_settles_each_attempt_with_unique_ids() -> None:
    calls = {"n": 0}

    def transport(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("simulated network timeout")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"status": "ok"}'}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160},
            },
        )

    cfg = Settings(
        ai_enabled=True,
        ai_provider="openai",
        ai_model="gpt-4o-mini",
        ai_api_key="test-fake-key",
        ai_max_retries=1,
        ai_timeout_seconds=2.0,
    )
    guard = _RecordingReservationGuard()

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            provider = OpenAICompatProvider(cfg, http_client=client)
            return await provider.generate_json_budgeted(
                [{"role": "user", "content": "check"}],
                task_name="assumption_analysis",
                budget_guard=guard,
                user_scope="actor-42",
                max_output_tokens=100,
            )

    res = asyncio.run(_run())
    assert res.parsed_json == {"status": "ok"}
    assert len(guard.reservations) == 2
    assert len(guard.settlements) == 2
    assert guard.settlements[0]["reservation_id"] == "res_test_1"
    assert guard.settlements[0]["billing_outcome"] == "unknown"
    assert guard.settlements[1]["reservation_id"] == "res_test_2"
    assert guard.settlements[1]["billing_outcome"] == "confirmed"
