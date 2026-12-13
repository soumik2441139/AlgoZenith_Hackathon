"""AI API cost-control guard: atomic pre-reservation, persisted counters, and user-isolated cache.

IMPORTANT: Application-level USD figures are conservative estimates (`application_estimated_usd`),
NOT provider-enforced billing caps. Always configure hard spending limits on your external AI
provider dashboard as well.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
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
    """Thread-safe quota & spend guard with upfront atomic reservation and optional disk persistence."""

    def __init__(
        self,
        *,
        daily_request_limit: int = 200,
        per_user_daily_limit: int = 30,
        monthly_budget_usd: float = 0.25,
        cache_max_entries: int = 256,
        state_path: Path | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.daily_request_limit = daily_request_limit
        self.per_user_daily_limit = per_user_daily_limit
        self.monthly_budget_usd = monthly_budget_usd
        self.cache_max_entries = cache_max_entries

        env_state = os.getenv("AI_BUDGET_STATE_PATH", "").strip()
        self._state_path: Path | None = state_path or (Path(env_state) if env_state else None)

        now = datetime.now(timezone.utc)
        self._day_key = now.strftime("%Y-%m-%d")
        self._month_key = now.strftime("%Y-%m")
        self._daily_global = 0
        self._daily_by_user: dict[str, int] = {}
        self._monthly_usd = 0.0
        self._cache: OrderedDict[str, Any] = OrderedDict()
        self._state_error = False
        self._load_state()

    def _load_state(self) -> None:
        if not self._state_path or not self._state_path.exists():
            return
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            required = {"day_key", "month_key", "daily_global", "daily_by_user", "monthly_usd"}
            if not required.issubset(data):
                raise ValueError("Incomplete budget ledger")
            self._day_key = str(data.get("day_key", self._day_key))
            self._month_key = str(data.get("month_key", self._month_key))
            self._daily_global = int(data.get("daily_global", 0))
            self._daily_by_user = {str(k): int(v) for k, v in (data.get("daily_by_user") or {}).items()}
            self._monthly_usd = float(data.get("monthly_usd", 0.0))
            if (self._daily_global < 0 or any(v < 0 for v in self._daily_by_user.values())
                    or not math.isfinite(self._monthly_usd) or self._monthly_usd < 0):
                raise ValueError("Invalid budget counters")
            self._roll_windows()
        except Exception:
            self._state_error = True

    def _save_state(self) -> bool:
        if not self._state_path:
            return True
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "day_key": self._day_key,
                        "month_key": self._month_key,
                        "daily_global": self._daily_global,
                        "daily_by_user": self._daily_by_user,
                        "monthly_usd": self._monthly_usd,
                    }
                ),
                encoding="utf-8",
            )
            tmp.replace(self._state_path)
            return True
        except Exception:
            self._state_error = True
            return False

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
        return hashlib.sha256(
            f"{user_scope}\x00{problem_id}\x00{source_code}".encode("utf-8", errors="ignore")
        ).hexdigest()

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

    def reserve_live_call(
        self,
        user_scope: str | None = None,
        *,
        estimated_prompt_tokens: int = 800,
        estimated_completion_tokens: int = 600,
    ) -> tuple[bool, str | None, float]:
        """Atomically reserve quota + estimated USD budget BEFORE invoking an external AI provider.

        Prevents concurrent requests from racing past daily or monthly limits.
        """
        est_cost = estimate_cost_usd(estimated_prompt_tokens, estimated_completion_tokens)
        with self._lock:
            if self._state_error:
                return False, "budget_state_unavailable", 0.0
            self._roll_windows()
            if self.monthly_budget_usd <= 0 or (self._monthly_usd + est_cost) > self.monthly_budget_usd:
                return False, "monthly_budget_exhausted", 0.0
            if self._daily_global >= self.daily_request_limit:
                return False, "daily_global_quota_exhausted", 0.0
            scope = user_scope or "anonymous"
            if self._daily_by_user.get(scope, 0) >= self.per_user_daily_limit:
                return False, "per_user_daily_quota_exhausted", 0.0

            self._daily_global += 1
            self._daily_by_user[scope] = self._daily_by_user.get(scope, 0) + 1
            self._monthly_usd += est_cost
            if not self._save_state():
                return False, "budget_state_unavailable", 0.0
            return True, None, est_cost

    def reconcile_usage(
        self,
        *,
        reserved_usd: float,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> float:
        """Adjust reserved spend to actual provider-reported token usage."""
        actual = estimate_cost_usd(prompt_tokens, completion_tokens)
        with self._lock:
            self._roll_windows()
            self._monthly_usd = max(0.0, self._monthly_usd - reserved_usd + actual)
            self._save_state()
        return actual

    # Backward-compatible helpers
    def allow_live_call(self, user_scope: str | None = None) -> tuple[bool, str | None]:
        with self._lock:
            if self._state_error:
                return False, "budget_state_unavailable"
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
        cost = estimate_cost_usd(prompt_tokens, completion_tokens)
        with self._lock:
            self._roll_windows()
            self._daily_global += 1
            scope = user_scope or "anonymous"
            self._daily_by_user[scope] = self._daily_by_user.get(scope, 0) + 1
            self._monthly_usd += cost
            self._save_state()
        return cost

    def snapshot(self) -> dict[str, Any]:
        """Return non-sensitive budget telemetry (explicitly labeled as application estimates)."""
        with self._lock:
            self._roll_windows()
            return {
                "day": self._day_key,
                "month": self._month_key,
                "daily_requests_used": self._daily_global,
                "daily_request_limit": self.daily_request_limit,
                "per_user_daily_limit": self.per_user_daily_limit,
                "application_estimated_monthly_usd": round(self._monthly_usd, 6),
                "monthly_budget_usd": self.monthly_budget_usd,
                "budget_exhausted": self._monthly_usd >= self.monthly_budget_usd,
                "provider_enforced": False,
                "cache_entries": len(self._cache),
            }
