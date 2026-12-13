"""AI API cost-control guard: daily/per-user quotas, monthly USD cap, and user-isolated cache."""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

# Conservative token pricing (USD per 1M tokens) — intentionally padded above gpt-4o-mini rates
DEFAULT_INPUT_USD_PER_1M = 0.30
DEFAULT_OUTPUT_USD_PER_1M = 1.20


def estimate_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    """Conservatively estimate LLM request cost in USD."""
    return (
        max(0, prompt_tokens) * (DEFAULT_INPUT_USD_PER_1M / 1_000_000.0)
        + max(0, completion_tokens) * (DEFAULT_OUTPUT_USD_PER_1M / 1_000_000.0)
    )


class AIBudgetGuard:
    """Thread-safe in-memory quota, monthly spend tracker, and user-isolated response cache."""

    def __init__(
        self,
        *,
        daily_request_limit: int = 200,
        per_user_daily_limit: int = 30,
        monthly_budget_usd: float = 0.25,
        cache_max_entries: int = 256,
    ) -> None:
        self._lock = threading.Lock()
        self.daily_request_limit = daily_request_limit
        self.per_user_daily_limit = per_user_daily_limit
        self.monthly_budget_usd = monthly_budget_usd
        self.cache_max_entries = cache_max_entries

        now = datetime.now(timezone.utc)
        self._day_key = now.strftime("%Y-%m-%d")
        self._month_key = now.strftime("%Y-%m")
        self._daily_global = 0
        self._daily_by_user: dict[str, int] = {}
        self._monthly_usd = 0.0
        self._cache: OrderedDict[str, Any] = OrderedDict()

    def _roll_windows(self) -> None:
        now = datetime.now(timezone.utc)
        day = now.strftime("%Y-%m-%d")
        month = now.strftime("%Y-%m")
        if day != self._day_key:
            self._day_key = day
            self._daily_global = 0
            self._daily_by_user.clear()
        if month != self._month_key:
            self._month_key = month
            self._monthly_usd = 0.0

    def cache_key(self, user_scope: str, problem_id: str, source_code: str) -> str:
        """Build a strictly user-isolated cache key; never shares private code across users."""
        if not user_scope:
            raise ValueError("user_scope is required for isolated AI caching.")
        digest = hashlib.sha256(
            f"{user_scope}\x00{problem_id}\x00{source_code}".encode("utf-8", errors="ignore")
        ).hexdigest()
        return digest

    def get_cached(self, user_scope: str | None, problem_id: str, source_code: str) -> Any | None:
        if not user_scope or self.cache_max_entries <= 0:
            return None
        key = self.cache_key(user_scope, problem_id, source_code)
        with self._lock:
            val = self._cache.get(key)
            if val is not None:
                self._cache.move_to_end(key)
            return val

    def put_cached(self, user_scope: str | None, problem_id: str, source_code: str, value: Any) -> None:
        if not user_scope or self.cache_max_entries <= 0:
            return
        key = self.cache_key(user_scope, problem_id, source_code)
        with self._lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > self.cache_max_entries:
                self._cache.popitem(last=False)

    def allow_live_call(self, user_scope: str | None = None) -> tuple[bool, str | None]:
        """Check whether a live external LLM call is permitted under configured quotas/budget."""
        with self._lock:
            self._roll_windows()
            if self.monthly_budget_usd <= 0 or self._monthly_usd >= self.monthly_budget_usd:
                return False, "monthly_budget_exhausted"
            if self._daily_global >= self.daily_request_limit:
                return False, "daily_global_quota_exhausted"
            scope = user_scope or "anonymous"
            if self._daily_by_user.get(scope, 0) >= self.per_user_daily_limit:
                return False, "per_user_daily_quota_exhausted"
            return True, None

    def record_usage(
        self,
        *,
        user_scope: str | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> float:
        """Record a completed live LLM call and return its conservative estimated USD cost."""
        cost = estimate_cost_usd(prompt_tokens, completion_tokens)
        with self._lock:
            self._roll_windows()
            self._daily_global += 1
            scope = user_scope or "anonymous"
            self._daily_by_user[scope] = self._daily_by_user.get(scope, 0) + 1
            self._monthly_usd += cost
        return cost

    def snapshot(self) -> dict[str, Any]:
        """Return non-sensitive budget telemetry suitable for /health."""
        with self._lock:
            self._roll_windows()
            return {
                "day": self._day_key,
                "month": self._month_key,
                "daily_requests_used": self._daily_global,
                "daily_request_limit": self.daily_request_limit,
                "per_user_daily_limit": self.per_user_daily_limit,
                "estimated_monthly_usd": round(self._monthly_usd, 6),
                "monthly_budget_usd": self.monthly_budget_usd,
                "budget_exhausted": self._monthly_usd >= self.monthly_budget_usd,
                "cache_entries": len(self._cache),
            }
