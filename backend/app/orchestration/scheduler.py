"""Intelligent execution scheduler with priority queues, anti-starvation aging,
per-user fairness, per-provider concurrency caps, and honest backpressure.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Dict, List, Optional


class PriorityClass(IntEnum):
    """Scheduling priority classes (lower integer = higher priority)."""

    INTERACTIVE_FAST = 1
    INTERACTIVE_STANDARD = 2
    PROBLEM_SETTER_MUTATION = 3
    BACKGROUND_MINIMIZATION = 4
    BATCH_REEVALUATION = 5


@dataclass(frozen=True)
class SchedulerLimits:
    """Bounded concurrency and queue-depth guardrails."""

    max_global_active: int = 8
    max_per_user_active: int = 2
    max_per_provider_active: int = 4
    max_queue_depth: int = 64
    aging_interval_seconds: float = 15.0
    max_aging_boost: int = 2


@dataclass
class ScheduledJob:
    """In-flight or queued execution request tracked by the scheduler."""

    job_id: str
    user_id: str
    provider_id: str
    priority: PriorityClass = PriorityClass.INTERACTIVE_STANDARD
    enqueued_at: float = field(default_factory=time.monotonic)
    started_at: Optional[float] = None

    def effective_priority(self, now: float, limits: SchedulerLimits) -> float:
        """Compute effective priority with bounded anti-starvation aging."""
        wait_seconds = max(0.0, now - self.enqueued_at)
        if limits.aging_interval_seconds <= 0:
            return float(self.priority)
        boost = min(
            float(limits.max_aging_boost),
            wait_seconds / limits.aging_interval_seconds,
        )
        return max(1.0, float(self.priority) - boost)


@dataclass(frozen=True)
class AdmitResult:
    """Result of attempting to enqueue a job into the scheduler."""

    admitted: bool
    reason: str
    queue_position: Optional[int] = None
    estimated_wait_seconds: Optional[float] = None


class ExecutionScheduler:
    """Thread-safe fair scheduler enforcing global, per-user, and per-provider caps.

    Provides honest backpressure when queue capacity is saturated rather than
    silently dropping or stalling jobs.
    """

    def __init__(self, limits: Optional[SchedulerLimits] = None) -> None:
        self._limits = limits or SchedulerLimits()
        self._lock = threading.Lock()
        self._queue: List[ScheduledJob] = []
        self._active: Dict[str, ScheduledJob] = {}
        self._user_active: Dict[str, int] = {}
        self._provider_active: Dict[str, int] = {}

    @property
    def limits(self) -> SchedulerLimits:
        return self._limits

    def admit(
        self,
        job_id: str,
        user_id: str,
        provider_id: str,
        priority: PriorityClass = PriorityClass.INTERACTIVE_STANDARD,
        now: Optional[float] = None,
    ) -> AdmitResult:
        """Enqueue a job if capacity permits, otherwise return honest backpressure."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if job_id in self._active or any(j.job_id == job_id for j in self._queue):
                return AdmitResult(
                    admitted=False,
                    reason=f"Job '{job_id}' is already scheduled or active",
                )
            if len(self._queue) >= self._limits.max_queue_depth:
                return AdmitResult(
                    admitted=False,
                    reason=(
                        f"Execution queue saturated ({len(self._queue)}/"
                        f"{self._limits.max_queue_depth}); retry shortly"
                    ),
                )

            job = ScheduledJob(
                job_id=job_id,
                user_id=user_id,
                provider_id=provider_id,
                priority=priority,
                enqueued_at=ts,
            )
            self._queue.append(job)
            position = len(self._queue)
            est_wait = round(position * 2.5, 1)
            return AdmitResult(
                admitted=True,
                reason="admitted",
                queue_position=position,
                estimated_wait_seconds=est_wait,
            )

    def dispatch_next(self, now: Optional[float] = None) -> Optional[ScheduledJob]:
        """Select and activate the highest-priority eligible job respecting all caps."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if len(self._active) >= self._limits.max_global_active:
                return None

            best_idx: Optional[int] = None
            best_key: Optional[tuple[float, float]] = None

            for idx, job in enumerate(self._queue):
                if self._user_active.get(job.user_id, 0) >= self._limits.max_per_user_active:
                    continue
                if (
                    self._provider_active.get(job.provider_id, 0)
                    >= self._limits.max_per_provider_active
                ):
                    continue

                sort_key = (job.effective_priority(ts, self._limits), job.enqueued_at)
                if best_key is None or sort_key < best_key:
                    best_key = sort_key
                    best_idx = idx

            if best_idx is None:
                return None

            chosen = self._queue.pop(best_idx)
            chosen.started_at = ts
            self._active[chosen.job_id] = chosen
            self._user_active[chosen.user_id] = self._user_active.get(chosen.user_id, 0) + 1
            self._provider_active[chosen.provider_id] = (
                self._provider_active.get(chosen.provider_id, 0) + 1
            )
            return chosen

    def complete(self, job_id: str) -> bool:
        """Release active concurrency slots when a job finishes or fails."""
        with self._lock:
            job = self._active.pop(job_id, None)
            if job is None:
                return False
            self._decrement(self._user_active, job.user_id)
            self._decrement(self._provider_active, job.provider_id)
            return True

    def cancel_queued(self, job_id: str) -> bool:
        """Remove a queued job before dispatch."""
        with self._lock:
            for idx, job in enumerate(self._queue):
                if job.job_id == job_id:
                    self._queue.pop(idx)
                    return True
            return False

    def snapshot(self) -> dict[str, object]:
        """Return a thread-safe operational summary for observability."""
        with self._lock:
            return {
                "active_count": len(self._active),
                "queued_count": len(self._queue),
                "max_global_active": self._limits.max_global_active,
                "max_per_user_active": self._limits.max_per_user_active,
                "max_per_provider_active": self._limits.max_per_provider_active,
                "max_queue_depth": self._limits.max_queue_depth,
                "active_by_provider": dict(self._provider_active),
            }

    @staticmethod
    def _decrement(counter: Dict[str, int], key: str) -> None:
        remaining = counter.get(key, 0) - 1
        if remaining <= 0:
            counter.pop(key, None)
        else:
            counter[key] = remaining
