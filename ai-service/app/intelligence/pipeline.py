"""Stages A–G Intelligence Pipeline Orchestrator with bounded caching, validation, and fallback."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections import OrderedDict
from typing import Any

from app.config import Settings
from app.explanations import build_deterministic_explanations, validate_or_fallback_hints
from app.intelligence.assumption_detector import detect_assumptions
from app.intelligence.personalization import compute_personalization
from app.intelligence.problem_understanding import understand_problem
from app.intelligence.source_reasoning import analyze_cpp_source
from app.intelligence.wrong_approaches import model_wrong_approaches_deterministic
from app.prompts import PROMPT_VERSION, build_analysis_messages, build_explanation_messages
from app.providers import BaseAIProvider, ProviderError, ProviderErrorKind, create_provider
from app.providers.openai_compat import OpenAICompatProvider
from app.providers.base import ProviderResult
from app.schemas import (
    AnalysisSource,
    AnalyzeRequest,
    AnalyzeResponse,
    Assumption,
    ExplainRequest,
    ExplainResponse,
    Hypothesis,
    MistakeCategory,
    ModelWrongApproachesRequest,
    ModelWrongApproachesResponse,
    ProblemUnderstanding,
    ResponseStatus,
    StrategyOrigin,
    TestStrategy,
    VerificationStatus,
    WrongApproach,
)
from app.security import detect_prompt_injection, redact_secrets
from app.security.budget import AIBudgetGuard
from app.strategies import STRATEGY_REGISTRY, rank_and_filter_strategies, resolve_strategy_kind

logger = logging.getLogger("codedna.ai.pipeline")


def create_budget_guard(settings: Settings):
    """Select the configured AI budget guard at startup (H2).

    - `AI_BUDGET_BACKEND=postgres`: instantiates `PostgresAIBudgetGuard` against
      `AI_BUDGET_DATABASE_URL` (fail-closed if URL is absent or unreachable).
    - `AI_BUDGET_BACKEND=file` (default): preserves existing single-process `AIBudgetGuard`.
    """
    if settings.ai_budget_backend == "postgres":
        from app.security.postgres_budget import FailClosedBudgetGuard, PostgresAIBudgetGuard

        db_url = (settings.ai_budget_database_url or "").strip()
        if not db_url:
            return FailClosedBudgetGuard(
                "AI_BUDGET_BACKEND=postgres requires AI_BUDGET_DATABASE_URL (fail-closed).",
                cache_max_entries=settings.ai_cache_max_entries,
            )
        try:
            return PostgresAIBudgetGuard(
                database_url=db_url,
                daily_request_limit=settings.ai_daily_request_limit,
                per_user_daily_limit=settings.ai_per_user_daily_limit,
                monthly_budget_usd=settings.ai_monthly_budget_usd,
                cache_max_entries=settings.ai_cache_max_entries,
            )
        except Exception as exc:
            logger.error("Failed to initialize PostgreSQL AI budget guard (fail-closed): %s", exc)
            return FailClosedBudgetGuard(
                f"budget_db_init_failed:{type(exc).__name__}",
                cache_max_entries=settings.ai_cache_max_entries,
            )

    return AIBudgetGuard(
        daily_request_limit=settings.ai_daily_request_limit,
        per_user_daily_limit=settings.ai_per_user_daily_limit,
        monthly_budget_usd=settings.ai_monthly_budget_usd,
        cache_max_entries=settings.ai_cache_max_entries,
    )


class IntelligencePipeline:
    """Orchestrates deterministic baseline, optional AI provider, validation, ranking, and fallback."""

    def __init__(
        self,
        settings: Settings,
        provider: BaseAIProvider | None = None,
        budget_guard: Any | None = None,
    ) -> None:
        self._settings = settings
        self._provider = provider if provider is not None else create_provider(settings)
        self._semaphore = asyncio.Semaphore(settings.ai_max_concurrency)
        self._cache: OrderedDict[str, AnalyzeResponse] = OrderedDict()
        self._budget = budget_guard if budget_guard is not None else create_budget_guard(settings)

    @property
    def budget(self) -> AIBudgetGuard:
        return self._budget

    @property
    def provider(self) -> BaseAIProvider | None:
        return self._provider

    async def _generate_with_budget(
        self, messages: list[dict[str, str]], task_name: str, user_scope: str,
    ) -> ProviderResult:
        """Keep actor context local to the invocation, including concurrent requests."""
        assert self._provider is not None
        if isinstance(self._provider, OpenAICompatProvider):
            return await self._provider.generate_json_budgeted(
                messages, task_name, self._budget, user_scope)
        reserved = 0.0
        if self._provider.provider_name != "mock":
            # Replaceable adapters without transport accounting reserve their
            # complete retry + repair allowance and retain it if usage is unknown.
            attempts = 2 + self._settings.ai_max_retries
            bound = len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 512
            allowed, reason, reserved = self._budget.reserve_live_call(
                user_scope, estimated_prompt_tokens=max(bound, 5000) * attempts,
                estimated_completion_tokens=self._settings.ai_max_output_tokens * attempts)
            if not allowed:
                raise ProviderError(ProviderErrorKind.COST_CONTROL,
                                    f"AI cost control active ({reason}).", retryable=False)
        result = await self._provider.generate_json(messages=messages, task_name=task_name)
        usage = result.token_usage
        if self._provider.provider_name != "mock" and usage and all(
            type(usage.get(k)) is int and usage[k] >= 0
            for k in ("prompt_tokens", "completion_tokens")
        ) and result.retries_used == 0:
            self._budget.reconcile_usage(reserved_usd=reserved,
                prompt_tokens=usage["prompt_tokens"], completion_tokens=usage["completion_tokens"])
        return result

    def _cache_key(self, req: AnalyzeRequest) -> str:
        raw = json.dumps(
            {
                "problem": req.problem.model_dump(mode="json"),
                "submission_id": req.candidate.submission_id,
                "source_sha": hashlib.sha256(req.candidate.source.encode("utf-8")).hexdigest(),
                "mistakes": [m.model_dump(mode="json") for m in req.relevant_mistakes],
                "supported": sorted(req.supported_strategies) if req.supported_strategies is not None else None,
                "analysis_config": req.analysis_config.model_dump(mode="json"),
                "provider": self._provider.provider_name if self._provider else "fallback",
                "model": self._provider.model_name if self._provider else "deterministic-v1",
                "prompt_version": PROMPT_VERSION,
                "registry_version": self._settings.strategy_registry_version,
            },
            sort_keys=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _get_cached(self, actor_id: str | None, key: str) -> AnalyzeResponse | None:
        if not actor_id or self._settings.ai_cache_max_entries <= 0:
            return None
        return self._budget.get_cached(actor_id, "analyze", key)

    def _put_cached(self, actor_id: str | None, key: str, response: AnalyzeResponse) -> None:
        if not actor_id or self._settings.ai_cache_max_entries <= 0:
            return
        self._budget.put_cached(actor_id, "analyze", key, response)

    def _deterministic_baseline_strategies(
        self,
        understanding: ProblemUnderstanding,
        assumptions: list[Assumption],
        extra_history_kinds: list[str],
    ) -> list[TestStrategy]:
        """Module K — Generate constraint-compatible deterministic baseline strategies."""
        strategies: list[TestStrategy] = []

        # 1. Strategies directly targeting detected assumptions
        for asm in assumptions:
            if asm.suggested_strategy_kind in STRATEGY_REGISTRY:
                strategies.append(
                    TestStrategy(
                        strategy_id=f"det-{asm.assumption_id}",
                        kind=asm.suggested_strategy_kind,
                        rationale=f"Targets suspected assumption: {asm.description}",
                        parameters={},
                        priority=84,
                        origin=StrategyOrigin.DETERMINISTIC,
                        suspected_approach=asm.mistake_category.value,
                        targeted_assumption_id=asm.assumption_id,
                        mistake_category=asm.mistake_category,
                        applicable_constraints=[asm.problem_property],
                    )
                )

        # 2. Universal constraint-grounded boundary strategies
        strategies.append(
            TestStrategy(
                strategy_id="det-min-size",
                kind="array.min_size",
                rationale="Verify minimum permitted input size and base-case handling.",
                parameters={"count": 2},
                priority=62,
                origin=StrategyOrigin.DETERMINISTIC,
                mistake_category=MistakeCategory.MISSING_EDGE_CASE,
            )
        )

        if understanding.allows_negative_values is True:
            strategies.append(
                TestStrategy(
                    strategy_id="det-negative-only",
                    kind="array.negative_only",
                    rationale="Negative values are permitted by formal schema; probe sign and initialization handling.",
                    parameters={"max_length": 5},
                    priority=68,
                    origin=StrategyOrigin.DETERMINISTIC,
                    mistake_category=MistakeCategory.INCORRECT_INITIALIZATION,
                )
            )

        if understanding.overflow_risk_from_constraints is True:
            strategies.append(
                TestStrategy(
                    strategy_id="det-overflow-sum",
                    kind="array.overflow_sum",
                    rationale="Formal bounds allow aggregates exceeding 32-bit signed integers.",
                    parameters={"length": min(understanding.max_input_size or 100, 100)},
                    priority=70,
                    origin=StrategyOrigin.DETERMINISTIC,
                    mistake_category=MistakeCategory.INTEGER_OVERFLOW,
                )
            )
            strategies.append(
                TestStrategy(
                    strategy_id="det-extreme-values",
                    kind="array.extreme_values",
                    rationale="Test exact minimum and maximum permitted element bounds.",
                    parameters={"max_length": 10},
                    priority=60,
                    origin=StrategyOrigin.DETERMINISTIC,
                    mistake_category=MistakeCategory.INTEGER_OVERFLOW,
                )
            )

        if understanding.allows_duplicates is True:
            strategies.append(
                TestStrategy(
                    strategy_id="det-duplicate-heavy",
                    kind="array.duplicate_heavy",
                    rationale="Duplicates are permitted; probe multiplicity and tie-breaking logic.",
                    parameters={"max_length": 10},
                    priority=58,
                    origin=StrategyOrigin.DETERMINISTIC,
                    mistake_category=MistakeCategory.DUPLICATE_HANDLING,
                )
            )

        if understanding.guaranteed_sorted is False:
            strategies.append(
                TestStrategy(
                    strategy_id="det-unsorted",
                    kind="array.unsorted",
                    rationale="Input is not guaranteed sorted; probe order-dependent assumptions.",
                    parameters={"max_length": 10},
                    priority=56,
                    origin=StrategyOrigin.DETERMINISTIC,
                    mistake_category=MistakeCategory.MISSING_SORTING_PREREQUISITE,
                )
            )

        if MistakeCategory.BINARY_SEARCH_BOUNDARY in understanding.common_failure_categories:
            strategies.append(
                TestStrategy(
                    strategy_id="det-search-boundary",
                    kind="search.boundary_positions",
                    rationale="Probe first index, last index, and single-element search boundaries.",
                    parameters={"positions": ["first", "last", "single"]},
                    priority=72,
                    origin=StrategyOrigin.DETERMINISTIC,
                    mistake_category=MistakeCategory.BINARY_SEARCH_BOUNDARY,
                )
            )
            strategies.append(
                TestStrategy(
                    strategy_id="det-search-missing",
                    kind="search.missing_target",
                    rationale="Probe absent targets below minimum, above maximum, and between adjacent values.",
                    parameters={"cases": ["below_min", "above_max", "between"]},
                    priority=64,
                    origin=StrategyOrigin.DETERMINISTIC,
                    mistake_category=MistakeCategory.BINARY_SEARCH_BOUNDARY,
                )
            )

        # 3. Strategies surfaced by relevant mistake history (will still pass constraint validation)
        for kind in extra_history_kinds:
            if kind in STRATEGY_REGISTRY:
                defn = STRATEGY_REGISTRY[kind]
                strategies.append(
                    TestStrategy(
                        strategy_id=f"hist-{kind.replace('.', '-')}",
                        kind=kind,
                        rationale=f"Added from relevant historical mistake profile ({defn.category.value}).",
                        parameters={},
                        priority=66,
                        origin=StrategyOrigin.DETERMINISTIC,
                        mistake_category=defn.category,
                    )
                )

        return strategies

    def _parse_ai_analysis_payload(
        self,
        payload: dict[str, Any],
        allowed_subset: set[str] | None,
    ) -> tuple[list[Assumption], list[WrongApproach], list[TestStrategy], list[str]]:
        """Stage D — Strictly validate AI provider JSON output and drop invalid entries."""
        warnings: list[str] = []
        ai_assumptions: list[Assumption] = []
        ai_wrong: list[WrongApproach] = []
        ai_strategies: list[TestStrategy] = []

        raw_assumptions = payload.get("assumptions")
        if raw_assumptions is not None and not isinstance(raw_assumptions, list):
            warnings.append("AI provider returned non-list 'assumptions' field; ignored.")
            raw_assumptions = []
        for idx, raw in enumerate(raw_assumptions or []):
            if not isinstance(raw, dict):
                continue
            try:
                cat_raw = str(raw.get("mistake_category", "unknown")).lower()
                cat = MistakeCategory(cat_raw) if cat_raw in MistakeCategory._value2member_map_ else MistakeCategory.UNKNOWN
                kind = resolve_strategy_kind(str(raw.get("suggested_strategy_kind", "")), allowed_subset=allowed_subset)
                if kind is None:
                    warnings.append(
                        f"Dropped AI assumption #{idx + 1}: unsupported strategy '{raw.get('suggested_strategy_kind')}'."
                    )
                    continue
                ai_assumptions.append(
                    Assumption(
                        assumption_id=str(raw.get("assumption_id") or f"ai-asm-{idx + 1}")[:120],
                        mistake_category=cat,
                        description=str(raw.get("description", ""))[:950] or "AI-proposed algorithmic assumption.",
                        code_location=None,  # Never trust unverified LLM line numbers
                        problem_property=str(raw.get("problem_property", "formal constraints"))[:250],
                        why_invalid=str(raw.get("why_invalid", ""))[:950] or "May fail on valid boundary inputs.",
                        suggested_strategy_kind=kind,
                        verification_status=VerificationStatus.AI_HYPOTHESIS,
                        origin="ai",  # Trusted internal provenance; never trust LLM-supplied ID prefix or origin
                        supporting_observations=[
                            str(o)[:200] for o in (raw.get("supporting_observations") or [])[:5]
                        ],
                    )
                )
            except Exception:
                warnings.append(f"Skipped malformed AI assumption entry #{idx + 1}.")

        raw_wrong = payload.get("wrong_approaches")
        if raw_wrong is not None and not isinstance(raw_wrong, list):
            warnings.append("AI provider returned non-list 'wrong_approaches' field; ignored.")
            raw_wrong = []
        for idx, raw in enumerate(raw_wrong or []):
            if not isinstance(raw, dict):
                continue
            try:
                cat_raw = str(raw.get("mistake_category", "unknown")).lower()
                cat = MistakeCategory(cat_raw) if cat_raw in MistakeCategory._value2member_map_ else MistakeCategory.UNKNOWN
                valid_kinds = [
                    k
                    for k in (
                        resolve_strategy_kind(str(s), allowed_subset=allowed_subset)
                        for s in (raw.get("recommended_strategy_kinds") or [])
                    )
                    if k is not None
                ]
                ai_wrong.append(
                    WrongApproach(
                        approach_id=str(raw.get("approach_id") or f"ai-wa-{idx + 1}")[:120],
                        mistake_category=cat,
                        description=str(raw.get("description", ""))[:950] or "Modeled wrong approach.",
                        underlying_assumption=str(raw.get("underlying_assumption", ""))[:500] or "Unverified assumption.",
                        why_programmers_choose_it=str(raw.get("why_programmers_choose_it", ""))[:500] or "Common shortcut.",
                        exposing_input_characteristics=str(raw.get("exposing_input_characteristics", ""))[:500] or "Boundary input.",
                        recommended_strategy_kinds=valid_kinds[:6],
                        expected_failure_behavior=str(raw.get("expected_failure_behavior", ""))[:500] or "Output mismatch.",
                        verification_status=VerificationStatus.AI_HYPOTHESIS,
                    )
                )
            except Exception:
                warnings.append(f"Skipped malformed AI wrong_approach entry #{idx + 1}.")

        raw_strats = payload.get("strategies")
        if raw_strats is not None and not isinstance(raw_strats, list):
            warnings.append("AI provider returned non-list 'strategies' field; ignored.")
            raw_strats = []
        for idx, raw in enumerate(raw_strats or []):
            if not isinstance(raw, dict):
                continue
            try:
                prio = raw.get("priority", 70)
                if not isinstance(prio, int) or isinstance(prio, bool):
                    prio = 70
                ai_strategies.append(
                    TestStrategy(
                        strategy_id=str(raw.get("strategy_id") or f"ai-strat-{idx + 1}")[:120],
                        kind=str(raw.get("kind", "")),
                        rationale=str(raw.get("rationale", "AI-recommended adversarial strategy."))[:950],
                        parameters=raw.get("parameters") if isinstance(raw.get("parameters"), dict) else {},
                        priority=max(0, min(100, prio)),
                        origin=StrategyOrigin.AI,
                        suspected_approach=str(raw["suspected_approach"])[:500] if raw.get("suspected_approach") else None,
                        targeted_assumption_id=str(raw["targeted_assumption_id"])[:120]
                        if raw.get("targeted_assumption_id")
                        else None,
                    )
                )
            except Exception:
                warnings.append(f"Skipped malformed AI strategy entry #{idx + 1}.")

        return ai_assumptions, ai_wrong, ai_strategies, warnings

    async def analyze(self, req: AnalyzeRequest) -> AnalyzeResponse:
        """Execute Stages A–F: problem understanding, source reasoning, assumptions, strategies, ranking."""
        t0 = time.perf_counter()
        cache_key = self._cache_key(req)
        cached = self._get_cached(req.actor_id, cache_key)
        if cached is not None:
            return cached.model_copy(
                update={
                    "request_id": req.request_id,
                    "warnings": list(dict.fromkeys(cached.warnings + ["Served from bounded local analysis cache."])),
                }
            )

        warnings: list[str] = []
        limitations: list[str] = [
            "Analysis identifies suspected hypotheses only; deterministic execution in validation-engine is required to verify failures.",
            "Static C++17 inspection does not compile or execute submitted source code.",
        ]

        # Stage A — Security check for prompt injection (log/warn, never obey)
        inj_code = detect_prompt_injection(req.candidate.source)
        inj_stmt = detect_prompt_injection(req.problem.statement)
        if inj_code or inj_stmt:
            warnings.append(
                "Potential prompt-injection pattern detected in untrusted input; isolated as non-executable data."
            )

        allowed_subset: set[str] | None = (
            set(req.supported_strategies) if req.supported_strategies is not None else None
        )

        # Stage B — Deterministic baseline (Modules A, B, C, D, J, K)
        understanding = understand_problem(req.problem)
        if understanding.statement_schema_inconsistencies:
            warnings.extend(understanding.statement_schema_inconsistencies)

        source_analysis = analyze_cpp_source(req.candidate.source)
        assumptions = detect_assumptions(req.problem, req.candidate.source, understanding, source_analysis)
        wrong_approaches = (
            model_wrong_approaches_deterministic(req.problem, understanding)
            if req.analysis_config.include_wrong_approaches
            else []
        )
        personalization = compute_personalization(
            records=req.relevant_mistakes,
            current_submission_id=req.candidate.submission_id,
            understanding=understanding,
        )
        candidate_strategies = self._deterministic_baseline_strategies(
            understanding=understanding,
            assumptions=assumptions,
            extra_history_kinds=personalization.extra_strategy_kinds,
        )

        analysis_source = AnalysisSource.RULE_BASED
        status = ResponseStatus.SUCCESS
        provider_name = "deterministic"
        model_name = "rule-based-v1"
        token_usage: dict[str, int] | None = None

        # Stage C — Optional AI-assisted enrichment
        should_call_ai = (
            req.analysis_config.allow_external_ai
            and self._provider is not None
            and (self._settings.use_mock_ai or self._settings.ai_enabled)
        )

        if not req.analysis_config.allow_external_ai or not self._settings.ai_enabled:
            if not self._settings.use_mock_ai:
                limitations.append("External AI disabled; returned deterministic rule-based intelligence only.")
                status = ResponseStatus.FALLBACK_USED
        elif self._provider is None:
            warnings.append("External AI provider credentials are not configured; using deterministic fallback.")
            status = ResponseStatus.FALLBACK_USED

        if should_call_ai and self._provider is not None:
            allowed_list = (
                sorted(allowed_subset & set(STRATEGY_REGISTRY))
                if allowed_subset is not None
                else sorted(STRATEGY_REGISTRY)
            )
            messages = build_analysis_messages(
                problem=req.problem,
                source=req.candidate.source,
                understanding=understanding,
                allowed_strategies=allowed_list,
                relevant_mistake_categories=[c.value for c in personalization.category_boosts],
            )
            try:
                async with self._semaphore:
                    ai_res = await self._generate_with_budget(
                        messages, "analyze", req.actor_id or "anonymous")
                provider_name = ai_res.provider
                model_name = ai_res.model
                token_usage = ai_res.token_usage
                warnings.extend(ai_res.warnings)

                ai_assumptions, ai_wrong, ai_strategies, parse_warnings = self._parse_ai_analysis_payload(
                    ai_res.parsed_json, allowed_subset=allowed_subset
                )
                warnings.extend(parse_warnings)

                # Independent LLM-only mode: do NOT merge or let deterministic categories shadow LLM detections
                if not req.analysis_config.include_deterministic_assumptions:
                    assumptions = list(ai_assumptions)
                else:
                    # Merge without duplicating existing categories/IDs
                    existing_asm_cats = {a.mistake_category for a in assumptions}
                    for a in ai_assumptions:
                        if a.mistake_category not in existing_asm_cats:
                            assumptions.append(a)
                            existing_asm_cats.add(a.mistake_category)

                if req.analysis_config.include_wrong_approaches:
                    existing_wa_cats = {w.mistake_category for w in wrong_approaches}
                    for w in ai_wrong:
                        if w.mistake_category not in existing_wa_cats:
                            wrong_approaches.append(w)
                            existing_wa_cats.add(w.mistake_category)

                candidate_strategies.extend(ai_strategies)
                analysis_source = AnalysisSource.MOCK if ai_res.is_mock else AnalysisSource.HYBRID
                status = ResponseStatus.SUCCESS
            except ProviderError as exc:
                warnings.append(
                    f"AI provider failed ({exc.kind.value}: {redact_secrets(exc.message)}); fell back to deterministic analysis."
                )
                analysis_source = AnalysisSource.RULE_BASED
                status = ResponseStatus.FALLBACK_USED
                provider_name = "deterministic" if exc.kind == ProviderErrorKind.COST_CONTROL else self._provider.provider_name
                model_name = "rule-based-v1" if exc.kind == ProviderErrorKind.COST_CONTROL else self._provider.model_name

        # Stage E — Deterministic strategy validation, deduplication, and prioritization
        ranked_strategies, rejected = rank_and_filter_strategies(
            candidates=candidate_strategies,
            understanding=understanding,
            allowed_subset=allowed_subset,
            historical_category_boosts=personalization.category_boosts,
            historical_strategy_boosts=personalization.strategy_boosts,
            user_priority_categories=req.analysis_config.user_priority_categories,
            max_strategies=req.analysis_config.max_strategies,
        )
        if rejected:
            warnings.append(
                f"Rejected {len(rejected)} unsupported or constraint-incompatible strategy recommendation(s)."
            )

        hypotheses = [
            Hypothesis(
                hypothesis_id=a.assumption_id,
                description=a.description,
                suspected_approach=a.mistake_category.value,
                verification_status=a.verification_status,
            )
            for a in assumptions
        ]

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        logger.info(
            "analyze_complete request_id=%s source=%s status=%s assumptions=%d strategies=%d rejected=%d duration_ms=%.2f",
            req.request_id,
            analysis_source.value,
            status.value,
            len(assumptions),
            len(ranked_strategies),
            len(rejected),
            elapsed_ms,
        )

        response = AnalyzeResponse(
            schema_version=self._settings.schema_version,
            request_id=req.request_id,
            analysis_id=f"analysis-{uuid.uuid4().hex[:12]}",
            submission_id=req.candidate.submission_id,
            status=status,
            analysis_source=analysis_source,
            provider=provider_name,
            model=model_name,
            prompt_version=PROMPT_VERSION,
            problem_understanding=understanding,
            source_analysis=source_analysis,
            hypotheses=hypotheses,
            assumptions=assumptions,
            wrong_approaches=wrong_approaches,
            strategies=ranked_strategies,
            personalization_summary=personalization.summary if req.relevant_mistakes else None,
            warnings=warnings,
            limitations=limitations,
            timing_ms=elapsed_ms,
            token_usage=token_usage,
        )
        if status == ResponseStatus.SUCCESS:
            self._put_cached(req.actor_id, cache_key, response)
        return response

    async def model_wrong_approaches(
        self, req: ModelWrongApproachesRequest
    ) -> ModelWrongApproachesResponse:
        """Problem Setter Mode — model distinct likely wrong approaches and targeting strategies."""
        t0 = time.perf_counter()
        understanding = understand_problem(req.problem)
        warnings: list[str] = list(understanding.statement_schema_inconsistencies)
        if detect_prompt_injection(req.problem.statement):
            warnings.append("Potential prompt-injection pattern detected in problem statement; treated as untrusted data.")

        allowed_subset = set(req.supported_strategies) if req.supported_strategies is not None else None
        approaches = model_wrong_approaches_deterministic(
            req.problem, understanding, max_approaches=req.max_approaches
        )

        candidate_strategies: list[TestStrategy] = []
        for idx, wa in enumerate(approaches):
            for k_idx, kind in enumerate(wa.recommended_strategy_kinds):
                candidate_strategies.append(
                    TestStrategy(
                        strategy_id=f"ps-{wa.approach_id}-{idx}-{k_idx}",
                        kind=kind,
                        rationale=f"Exposes wrong approach '{wa.approach_id}': {wa.exposing_input_characteristics}",
                        parameters={},
                        priority=80 - min(20, idx * 4),
                        origin=StrategyOrigin.DETERMINISTIC,
                        suspected_approach=wa.description[:200],
                        mistake_category=wa.mistake_category,
                    )
                )

        ranked, rejected = rank_and_filter_strategies(
            candidates=candidate_strategies,
            understanding=understanding,
            allowed_subset=allowed_subset,
            max_strategies=10,
        )
        if rejected:
            warnings.append(f"Filtered {len(rejected)} strategy candidate(s) incompatible with constraints or registry.")

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return ModelWrongApproachesResponse(
            schema_version=self._settings.schema_version,
            request_id=req.request_id,
            status=ResponseStatus.SUCCESS,
            analysis_source=AnalysisSource.RULE_BASED,
            provider="deterministic",
            model="rule-based-v1",
            problem_understanding=understanding,
            wrong_approaches=approaches,
            strategies=ranked,
            warnings=warnings,
            limitations=[
                "Modeled wrong approaches are hypotheses until evaluated via mutation testing in validation-engine."
            ],
            timing_ms=elapsed_ms,
        )

    async def explain(self, req: ExplainRequest) -> ExplainResponse:
        """Stage G — Generate evidence-grounded explanations and progressive reasoning hints."""
        t0 = time.perf_counter()
        warnings: list[str] = []
        limitations = [
            "Observed facts are strictly grounded in the supplied ValidationReport; root causes are inferred hypotheses.",
            "Progressive hints are filtered to prevent disclosing complete corrected implementations.",
        ]

        if detect_prompt_injection(req.candidate.source) or detect_prompt_injection(req.problem.statement):
            warnings.append("Potential prompt-injection pattern detected; isolated as non-executable data.")

        # Always compute deterministic evidence-grounded baseline first
        explanations = build_deterministic_explanations(
            problem=req.problem,
            candidate=req.candidate,
            report=req.validation_report,
            previous_assumptions=req.previous_assumptions,
        )

        analysis_source = AnalysisSource.RULE_BASED
        status = ResponseStatus.SUCCESS
        provider_name = "deterministic"
        model_name = "rule-based-v1"
        token_usage: dict[str, int] | None = None

        # Only invoke AI for enrichment when there is an actual verified counterexample
        has_actionable_ce = any(e.counterexample_id is not None and e.hints for e in explanations)
        should_call_ai = (
            has_actionable_ce
            and req.allow_external_ai
            and self._provider is not None
            and (self._settings.use_mock_ai or self._settings.ai_enabled)
        )

        if has_actionable_ce and (not req.allow_external_ai or not self._settings.ai_enabled) and not self._settings.use_mock_ai:
            status = ResponseStatus.FALLBACK_USED
            limitations.append("External AI disabled; returned deterministic evidence-grounded explanation.")
        elif has_actionable_ce and self._provider is None:
            status = ResponseStatus.FALLBACK_USED
            warnings.append("External AI provider credentials are not configured; using deterministic explanation.")

        if should_call_ai and self._provider is not None:
            primary = next(e for e in explanations if e.counterexample_id is not None and e.hints)
            evidence_summary = {
                "report_id": req.validation_report.report_id,
                "verdict": req.validation_report.verdict.value,
                "counterexample_id": primary.counterexample_id,
                "observed_facts": primary.observed_facts,
                "expected_behavior": primary.expected_behavior,
                "observed_behavior": primary.observed_behavior,
            }
            messages = build_explanation_messages(
                problem=req.problem,
                source=req.candidate.source,
                report=req.validation_report,
                evidence_summary=evidence_summary,
            )
            try:
                async with self._semaphore:
                    ai_res = await self._generate_with_budget(
                        messages, "explain", req.actor_id or "anonymous")
                provider_name = ai_res.provider
                model_name = ai_res.model
                token_usage = ai_res.token_usage
                warnings.extend(ai_res.warnings)

                parsed = ai_res.parsed_json
                safe_hints, hint_warnings = validate_or_fallback_hints(
                    parsed.get("hints"), primary.hints
                )
                warnings.extend(hint_warnings)

                cat_raw = str(parsed.get("suggested_mistake_category", "")).lower()
                cat = (
                    MistakeCategory(cat_raw)
                    if cat_raw in MistakeCategory._value2member_map_ and cat_raw != "unknown"
                    else primary.suggested_mistake_category
                )

                updated_primary = primary.model_copy(
                    update={
                        "root_cause_hypothesis": str(parsed.get("root_cause_hypothesis") or primary.root_cause_hypothesis)[:980],
                        "conceptual_explanation": str(parsed.get("conceptual_explanation") or primary.conceptual_explanation)[:980],
                        "suggested_mistake_category": cat,
                        "hints": safe_hints,
                        "origin": "mock" if ai_res.is_mock else "hybrid",
                    }
                )
                explanations = [
                    updated_primary if e.explanation_id == primary.explanation_id else e
                    for e in explanations
                ]
                analysis_source = AnalysisSource.MOCK if ai_res.is_mock else AnalysisSource.HYBRID
                status = ResponseStatus.SUCCESS
            except ProviderError as exc:
                warnings.append(
                    f"AI provider failed during explanation ({exc.kind.value}: {redact_secrets(exc.message)}); using deterministic explanation."
                )
                analysis_source = AnalysisSource.RULE_BASED
                status = ResponseStatus.FALLBACK_USED
                provider_name = "deterministic" if exc.kind == ProviderErrorKind.COST_CONTROL else self._provider.provider_name
                model_name = "rule-based-v1" if exc.kind == ProviderErrorKind.COST_CONTROL else self._provider.model_name

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return ExplainResponse(
            schema_version=self._settings.schema_version,
            request_id=req.request_id,
            status=status,
            analysis_source=analysis_source,
            provider=provider_name,
            model=model_name,
            explanations=explanations,
            warnings=warnings,
            limitations=limitations,
            timing_ms=elapsed_ms,
            token_usage=token_usage,
        )
