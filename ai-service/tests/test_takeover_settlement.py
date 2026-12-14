import asyncio
import tempfile
import unittest
from pathlib import Path

import httpx
from app.config import Settings
from app.main import create_app
from app.providers.openai_compat import OpenAICompatProvider


class ProductionSettlementTest(unittest.TestCase):
    def test_production_guard_settles_actual_transport_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(AI_ENABLED=True, AI_API_KEY='test-only', AI_BUDGET_BACKEND='postgres',
                AI_BUDGET_DATABASE_URL=f'sqlite:///{Path(tmp)/"guard.db"}')
            application = create_app(settings=cfg)
            guard = application.state.pipeline.budget

            async def exercise():
                transport = httpx.MockTransport(lambda request: httpx.Response(200, json={
                    'choices': [{'message': {'content': '{}'}}],
                    'usage': {'prompt_tokens': 1, 'completion_tokens': 1}}))
                async with httpx.AsyncClient(transport=transport) as client:
                    provider = OpenAICompatProvider(cfg, http_client=client)
                    await provider.generate_json_budgeted([{'role': 'user', 'content': 'test'}],
                        'analyze', guard, 'actor')

            try:
                asyncio.run(exercise())
                self.assertAlmostEqual(guard.snapshot()['spent_usd'], 0.000002, places=6)
                self.assertEqual(guard.snapshot()['reserved_usd'], 0)
            finally:
                guard._engine.dispose()
