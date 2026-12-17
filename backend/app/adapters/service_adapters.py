"""Replaceable HTTPX adapters for AI Intelligence Service and Adversarial Validation Engine."""

from __future__ import annotations

import httpx

from backend.app.config.provider_capabilities import is_remote_execution_provider
from backend.app.config.settings import Settings
from backend.app.mocks.mock_ai import MockAIServiceAdapter
from backend.app.mocks.mock_validation import MockValidationEngineAdapter
from backend.app.schemas.contracts import (
    AIAnalysis,
    Explanation,
    MutantInput,
    MutationReport,
    StructuredError,
    TestStrategy,
    ValidationReport,
    Verdict,
)
from database.models import Problem


class ServiceUnavailableError(RuntimeError):
    def __init__(self, structured_error: StructuredError):
        super().__init__(structured_error.message)
        self.structured_error = structured_error


class AIServiceAdapter:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.mock = MockAIServiceAdapter()

    async def health(self) -> dict:
        if self.cfg.use_mock_ai:
            return await self.mock.health()
        probe_timeout = min(self.cfg.service_timeout_seconds, 12.0 if self.cfg.payg_mode else 5.0)
        try:
            async with httpx.AsyncClient(timeout=probe_timeout) as client:
                resp = await client.get(f"{self.cfg.ai_service_url.rstrip('/')}/health")
                resp.raise_for_status()
                data = resp.json()
                external_enabled = bool(data.get("external_ai_enabled", False))
                creds_configured = bool(data.get("credentials_configured", False))
                degraded = external_enabled and not creds_configured
                external_live = external_enabled and creds_configured
                if degraded:
                    status = "degraded"
                elif not external_enabled:
                    status = "disabled"
                else:
                    status = "ok"
                return {
                    "status": status,
                    "mode": "real",
                    "is_simulated": False,
                    "service_available": True,
                    "provider_mode": data.get("provider_mode"),
                    "external_ai_enabled": external_enabled,
                    "credentials_configured": creds_configured,
                    "external_ai_live": external_live,
                    "fallback_active": not external_live,
                    "details": data,
                    **(
                        {"error": "External AI is enabled, but provider credentials are not configured; using deterministic fallback."}
                        if degraded
                        else {}
                    ),
                }
        except httpx.TimeoutException:
            return {
                "status": "starting",
                "mode": "real",
                "is_simulated": False,
                "service_available": False,
                "external_ai_enabled": False,
                "credentials_configured": False,
                "external_ai_live": False,
                "fallback_active": False,
                "error": "AI service is starting or warming up from scale-to-zero; refresh shortly.",
                "url": self.cfg.ai_service_url,
            }
        except Exception as exc:
            return {
                "status": "unavailable",
                "mode": "real",
                "is_simulated": False,
                "service_available": False,
                "external_ai_enabled": False,
                "credentials_configured": False,
                "external_ai_live": False,
                "fallback_active": False,
                "error": str(exc),
                "url": self.cfg.ai_service_url,
            }

    async def analyze_submission(
        self,
        problem: Problem,
        source_code: str,
        mistake_history: list[dict],
        profile_id: str | None = None,
    ) -> AIAnalysis:
        if self.cfg.use_mock_ai:
            return await self.mock.analyze_submission(problem, source_code, mistake_history, profile_id=profile_id)
        payload = {
            "problem_id": problem.problem_id,
            "statement": problem.statement,
            "constraints": problem.constraints,
            "formal_schema": problem.formal_schema or {},
            "source_code": source_code,
            "mistake_history": mistake_history,
            "actor_id": profile_id,
        }
        try:
            async with httpx.AsyncClient(timeout=self.cfg.service_timeout_seconds) as client:
                resp = await client.post(f"{self.cfg.ai_service_url.rstrip('/')}/api/v1/analyze", json=payload)
                resp.raise_for_status()
                return AIAnalysis.model_validate(resp.json())
        except Exception as exc:
            raise ServiceUnavailableError(
                StructuredError(
                    code="AI_SERVICE_UNAVAILABLE",
                    message=f"AI service unavailable or returned invalid schema: {exc}",
                    service="ai-service",
                    retryable=True,
                )
            ) from exc

    async def explain_report(
        self,
        problem: Problem,
        source_code: str,
        report: ValidationReport,
        profile_id: str | None = None,
    ) -> Explanation:
        if self.cfg.use_mock_ai:
            return await self.mock.explain_report(problem, source_code, report)
        payload = {
            "problem_id": problem.problem_id,
            "statement": problem.statement,
            "source_code": source_code,
            "validation_report": report.model_dump(),
            "actor_id": profile_id,
        }
        try:
            async with httpx.AsyncClient(timeout=self.cfg.service_timeout_seconds) as client:
                resp = await client.post(f"{self.cfg.ai_service_url.rstrip('/')}/api/v1/explain", json=payload)
                resp.raise_for_status()
                return Explanation.model_validate(resp.json())
        except Exception as exc:
            raise ServiceUnavailableError(
                StructuredError(
                    code="AI_EXPLANATION_UNAVAILABLE",
                    message=f"AI explanation service unavailable: {exc}",
                    service="ai-service",
                    retryable=True,
                )
            ) from exc


class ValidationEngineAdapter:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.mock = MockValidationEngineAdapter()

    async def health(self) -> dict:
        if self.cfg.use_mock_validation:
            return await self.mock.health()
        if is_remote_execution_provider(self.cfg.execution_provider):
            provider = self.cfg.execution_provider
            trigger_mode = self.cfg.modal_consumer_trigger_mode
            trigger_configured = (
                (
                    trigger_mode == "azure_aca_job"
                    and bool(self.cfg.azure_modal_consumer_job_name)
                    and bool(self.cfg.azure_subscription_id)
                    and bool(self.cfg.azure_resource_group)
                )
                or (trigger_mode == "webhook" and bool(self.cfg.modal_consumer_webhook_url))
            )
            if not trigger_configured:
                return {
                    "status": "not_configured",
                    "mode": "real",
                    "execution_provider": provider,
                    "consumer_trigger": trigger_mode,
                    "consumer_job": self.cfg.azure_modal_consumer_job_name or None,
                    "is_simulated": False,
                    "sandbox_ready": False,
                    "error": f"{provider.capitalize()} consumer trigger '{trigger_mode}' is not fully configured.",
                }
            return {
                "status": "ok",
                "mode": "real",
                "execution_provider": provider,
                "dispatch_mode": "qstash" if self.cfg.qstash_enabled else "direct",
                "consumer_trigger": trigger_mode,
                "consumer_job": self.cfg.azure_modal_consumer_job_name or None,
                "is_simulated": False,
                "sandbox_ready": True,
                "details": {
                    "provider": provider,
                    "consumer_trigger": trigger_mode,
                    "consumer_job": self.cfg.azure_modal_consumer_job_name or None,
                    "qstash_enabled": self.cfg.qstash_enabled,
                },
            }
        probe_timeout = min(self.cfg.service_timeout_seconds, 12.0 if self.cfg.payg_mode else 5.0)
        try:
            async with httpx.AsyncClient(timeout=probe_timeout) as client:
                resp = await client.get(f"{self.cfg.validation_engine_url.rstrip('/')}/health")
                resp.raise_for_status()
                data = resp.json()
                sandbox_ready = bool(data.get("sandbox_ready", False))
                return {
                    "status": "ok" if sandbox_ready else "degraded",
                    "mode": "real",
                    "execution_provider": data.get("execution_provider", self.cfg.execution_provider),
                    "is_simulated": False,
                    "sandbox_ready": sandbox_ready,
                    "details": data,
                    **(
                        {"error": "Validation engine is reachable, but the isolated C++17 sandbox is not ready."}
                        if not sandbox_ready
                        else {}
                    ),
                }
        except httpx.TimeoutException:
            return {
                "status": "starting",
                "mode": "real",
                "execution_provider": self.cfg.execution_provider,
                "is_simulated": False,
                "sandbox_ready": False,
                "error": "Validation engine is starting or warming up; refresh shortly.",
                "url": self.cfg.validation_engine_url,
            }
        except Exception as exc:
            return {
                "status": "unavailable",
                "mode": "real",
                "execution_provider": self.cfg.execution_provider,
                "is_simulated": False,
                "sandbox_ready": False,
                "error": str(exc),
                "url": self.cfg.validation_engine_url,
            }

    async def validate_solution(
        self,
        problem: Problem,
        source_code: str,
        strategies: list[TestStrategy],
        test_count: int = 30,
        seed: int = 42,
        minimization_enabled: bool = True,
    ) -> ValidationReport:
        if self.cfg.use_mock_validation:
            return await self.mock.validate_solution(
                problem=problem,
                source_code=source_code,
                strategies=strategies,
                test_count=test_count,
                seed=seed,
                minimization_enabled=minimization_enabled,
            )
        payload = {
            "problem_id": problem.problem_id,
            "formal_schema": problem.formal_schema,
            "constraints": problem.constraints,
            "reference_solution": problem.reference_solution,
            "candidate_solution": source_code,
            "strategies": [s.model_dump() for s in strategies],
            "test_count": test_count,
            "seed": seed,
            "minimization_enabled": minimization_enabled,
        }
        try:
            async with httpx.AsyncClient(timeout=self.cfg.service_timeout_seconds) as client:
                resp = await client.post(
                    f"{self.cfg.validation_engine_url.rstrip('/')}/api/v1/validate",
                    json=payload,
                )
                resp.raise_for_status()
                return ValidationReport.model_validate(resp.json())
        except Exception as exc:
            return ValidationReport(
                verdict=Verdict.infrastructure_failure,
                tests_executed=0,
                tests_passed=0,
                tests_failed=0,
                tests_inconclusive=0,
                results=[],
                strategies_used=[s.strategy_id for s in strategies],
                seed=seed,
                runtime_info="unavailable",
                diagnostics="Validation engine is unreachable. No execution results were fabricated.",
                error=StructuredError(
                    code="VALIDATION_ENGINE_UNAVAILABLE",
                    message=f"Could not reach validation engine: {exc}",
                    service="validation-engine",
                    retryable=True,
                ),
                data_source="real",
                is_simulated=False,
            )

    async def evaluate_test_suite(
        self,
        problem: Problem,
        reference_solution: str,
        mutants: list[MutantInput],
        strategies: list[TestStrategy],
        test_count: int = 25,
        seed: int = 42,
    ) -> MutationReport:
        if self.cfg.use_mock_validation:
            return await self.mock.evaluate_test_suite(
                problem=problem,
                reference_solution=reference_solution,
                mutants=mutants,
                strategies=strategies,
                test_count=test_count,
                seed=seed,
            )
        payload = {
            "problem_id": problem.problem_id,
            "formal_schema": problem.formal_schema,
            "constraints": problem.constraints,
            "reference_solution": reference_solution,
            "mutants": [m.model_dump() for m in mutants],
            "strategies": [s.model_dump() for s in strategies],
            "test_count": test_count,
            "seed": seed,
        }
        try:
            async with httpx.AsyncClient(timeout=self.cfg.service_timeout_seconds) as client:
                resp = await client.post(
                    f"{self.cfg.validation_engine_url.rstrip('/')}/api/v1/evaluate-suite",
                    json=payload,
                )
                resp.raise_for_status()
                return MutationReport.model_validate(resp.json())
        except Exception as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                try:
                    engine_error = StructuredError.model_validate(exc.response.json()["error"])
                except (ValueError, KeyError, TypeError):
                    pass
                else:
                    raise ServiceUnavailableError(engine_error) from exc
            raise ServiceUnavailableError(
                StructuredError(
                    code="VALIDATION_ENGINE_UNAVAILABLE",
                    message=f"Validation engine unavailable for mutation evaluation: {exc}",
                    service="validation-engine",
                    retryable=True,
                )
            ) from exc
