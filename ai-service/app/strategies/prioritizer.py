"""Module F — Deterministic, transparent strategy prioritization and deduplication."""

from __future__ import annotations

from app.schemas import MistakeCategory, ProblemUnderstanding, TestStrategy
from app.strategies.registry import STRATEGY_REGISTRY, validate_strategy


def rank_and_filter_strategies(
    candidates: list[TestStrategy],
    understanding: ProblemUnderstanding,
    allowed_subset: set[str] | None = None,
    historical_category_boosts: dict[MistakeCategory, int] | None = None,
    historical_strategy_boosts: dict[str, int] | None = None,
    user_priority_categories: list[MistakeCategory] | None = None,
    max_strategies: int = 8,
) -> tuple[list[TestStrategy], list[dict[str, str]]]:
    """Validate, deduplicate, score deterministically, and preserve category diversity.

    Priority score definition (0–100):
      A strategy selection preference score, NOT a probability that a bug exists.
      Formula:
        base = strategy.priority (clamped 10..85)
        + assumption_bonus (10 if linked to a detected assumption)
        + history_boost (0..18 from relevant historical mistakes)
        + user_priority_boost (8 if in user_priority_categories)
        - cost_penalty (0..8 based on registry estimated_cost)
      Clamped to [0, 100].
    """
    hist_cat = historical_category_boosts or {}
    hist_strat = historical_strategy_boosts or {}
    user_cats = set(user_priority_categories or [])

    rejected: list[dict[str, str]] = []
    dedup_by_kind: dict[str, TestStrategy] = {}

    for raw in candidates:
        ok, reason, validated = validate_strategy(raw, understanding, allowed_subset=allowed_subset)
        if not ok or validated is None:
            rejected.append({"strategy_id": raw.strategy_id, "kind": raw.kind, "reason": reason or "invalid"})
            continue

        defn = STRATEGY_REGISTRY[validated.kind]
        base = max(10, min(85, validated.priority))
        assumption_bonus = 10 if validated.targeted_assumption_id else 0
        cat_boost = hist_cat.get(validated.mistake_category or defn.category, 0)
        strat_boost = hist_strat.get(validated.kind, 0)
        history_boost = min(18, cat_boost + strat_boost)
        user_boost = 8 if (validated.mistake_category in user_cats) else 0
        cost_penalty = max(0, (defn.estimated_cost - 1) * 2)

        final_priority = max(0, min(100, base + assumption_bonus + history_boost + user_boost - cost_penalty))
        scored = validated.model_copy(update={"priority": final_priority})

        existing = dedup_by_kind.get(scored.kind)
        if existing is None or scored.priority > existing.priority:
            dedup_by_kind[scored.kind] = scored

    # Sort deterministically by (-priority, estimated_cost, kind)
    all_scored = sorted(
        dedup_by_kind.values(),
        key=lambda s: (-s.priority, STRATEGY_REGISTRY[s.kind].estimated_cost, s.kind),
    )

    if len(all_scored) <= max_strategies:
        return all_scored, rejected

    # Diversity-preserving selection: pick top per distinct category first (up to half budget),
    # then fill remaining slots by highest priority so one historical weakness never crowds out
    # unrelated boundary tests.
    selected: list[TestStrategy] = []
    seen_kinds: set[str] = set()
    seen_categories: set[MistakeCategory] = set()
    diversity_quota = max(2, max_strategies // 2)

    for strat in all_scored:
        cat = strat.mistake_category or STRATEGY_REGISTRY[strat.kind].category
        if cat not in seen_categories and len(selected) < diversity_quota:
            selected.append(strat)
            seen_kinds.add(strat.kind)
            seen_categories.add(cat)

    for strat in all_scored:
        if len(selected) >= max_strategies:
            break
        if strat.kind not in seen_kinds:
            selected.append(strat)
            seen_kinds.add(strat.kind)

    selected.sort(key=lambda s: (-s.priority, STRATEGY_REGISTRY[s.kind].estimated_cost, s.kind))
    return selected, rejected
