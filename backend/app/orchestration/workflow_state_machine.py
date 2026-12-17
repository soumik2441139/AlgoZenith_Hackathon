"""Durable workflow state machine and progressive event model for CodeDNA V2."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, FrozenSet, List, Optional


class WorkflowStateV2(str, Enum):
    """Explicit lifecycle states for durable validation workflows."""

    QUEUED = "queued"
    DISPATCHED = "dispatched"
    ANALYZING = "analyzing"
    COMPILING = "compiling"
    EXECUTING = "executing"
    MINIMIZING = "minimizing"
    EXPLAINING = "explaining"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    INCONCLUSIVE = "inconclusive"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATES: FrozenSet[WorkflowStateV2] = frozenset(
    {
        WorkflowStateV2.COMPLETED,
        WorkflowStateV2.PARTIALLY_COMPLETED,
        WorkflowStateV2.INCONCLUSIVE,
        WorkflowStateV2.FAILED,
        WorkflowStateV2.CANCELLED,
    }
)


ALLOWED_TRANSITIONS: Dict[WorkflowStateV2, FrozenSet[WorkflowStateV2]] = {
    WorkflowStateV2.QUEUED: frozenset(
        {
            WorkflowStateV2.DISPATCHED,
            WorkflowStateV2.ANALYZING,
            WorkflowStateV2.COMPILING,
            WorkflowStateV2.FAILED,
            WorkflowStateV2.CANCELLED,
        }
    ),
    WorkflowStateV2.DISPATCHED: frozenset(
        {
            WorkflowStateV2.ANALYZING,
            WorkflowStateV2.COMPILING,
            WorkflowStateV2.FAILED,
            WorkflowStateV2.CANCELLED,
        }
    ),
    WorkflowStateV2.ANALYZING: frozenset(
        {
            WorkflowStateV2.COMPILING,
            WorkflowStateV2.EXECUTING,
            WorkflowStateV2.INCONCLUSIVE,
            WorkflowStateV2.FAILED,
            WorkflowStateV2.CANCELLED,
        }
    ),
    WorkflowStateV2.COMPILING: frozenset(
        {
            WorkflowStateV2.EXECUTING,
            WorkflowStateV2.COMPLETED,
            WorkflowStateV2.INCONCLUSIVE,
            WorkflowStateV2.FAILED,
            WorkflowStateV2.CANCELLED,
        }
    ),
    WorkflowStateV2.EXECUTING: frozenset(
        {
            WorkflowStateV2.MINIMIZING,
            WorkflowStateV2.EXPLAINING,
            WorkflowStateV2.COMPLETED,
            WorkflowStateV2.PARTIALLY_COMPLETED,
            WorkflowStateV2.INCONCLUSIVE,
            WorkflowStateV2.FAILED,
            WorkflowStateV2.CANCELLED,
        }
    ),
    WorkflowStateV2.MINIMIZING: frozenset(
        {
            WorkflowStateV2.EXPLAINING,
            WorkflowStateV2.COMPLETED,
            WorkflowStateV2.PARTIALLY_COMPLETED,
            WorkflowStateV2.FAILED,
            WorkflowStateV2.CANCELLED,
        }
    ),
    WorkflowStateV2.EXPLAINING: frozenset(
        {
            WorkflowStateV2.COMPLETED,
            WorkflowStateV2.PARTIALLY_COMPLETED,
            WorkflowStateV2.INCONCLUSIVE,
            WorkflowStateV2.FAILED,
            WorkflowStateV2.CANCELLED,
        }
    ),
    WorkflowStateV2.COMPLETED: frozenset(),
    WorkflowStateV2.PARTIALLY_COMPLETED: frozenset(),
    WorkflowStateV2.INCONCLUSIVE: frozenset(),
    WorkflowStateV2.FAILED: frozenset(),
    WorkflowStateV2.CANCELLED: frozenset(),
}


class InvalidStateTransitionError(ValueError):
    """Raised when a workflow attempts an illegal state transition."""


def validate_transition(
    current: WorkflowStateV2,
    target: WorkflowStateV2,
) -> WorkflowStateV2:
    """Validate and return the next workflow state or raise InvalidStateTransitionError."""
    if current == target:
        return target
    allowed = ALLOWED_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise InvalidStateTransitionError(
            f"Illegal workflow state transition: {current.value} -> {target.value}"
        )
    return target


class ProgressEventType(str, Enum):
    """16 structured progressive workflow events for streaming/polling UIs."""

    JOB_QUEUED = "job.queued"
    JOB_DISPATCHED = "job.dispatched"
    PROVIDER_SELECTED = "provider.selected"
    ANALYSIS_STARTED = "analysis.started"
    ANALYSIS_COMPLETED = "analysis.completed"
    COMPILE_STARTED = "compile.started"
    COMPILE_SUCCEEDED = "compile.succeeded"
    COMPILE_FAILED = "compile.failed"
    TESTS_GENERATED = "tests.generated"
    BATCH_STARTED = "batch.started"
    CASE_COMPLETED = "case.completed"
    COUNTEREXAMPLE_FOUND = "counterexample.found"
    MINIMIZATION_STARTED = "minimization.started"
    MINIMIZATION_COMPLETED = "minimization.completed"
    EXPLANATION_READY = "explanation.ready"
    WORKFLOW_FINISHED = "workflow.finished"


@dataclass(frozen=True)
class ProgressEvent:
    """Immutable structured event emitted along a validation workflow."""

    job_id: str
    event_type: ProgressEventType
    state: WorkflowStateV2
    sequence: int
    message: str
    payload: Dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class WorkflowProgressTracker:
    """In-memory durable-compatible state & ordered event tracker for a single job."""

    def __init__(self, job_id: str, initial_state: WorkflowStateV2 = WorkflowStateV2.QUEUED) -> None:
        self.job_id = job_id
        self.state = initial_state
        self._events: List[ProgressEvent] = []

    @property
    def events(self) -> List[ProgressEvent]:
        return list(self._events)

    def transition(
        self,
        target: WorkflowStateV2,
        event_type: ProgressEventType,
        message: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> ProgressEvent:
        """Transition state (validated) and append an ordered ProgressEvent."""
        self.state = validate_transition(self.state, target)
        event = ProgressEvent(
            job_id=self.job_id,
            event_type=event_type,
            state=self.state,
            sequence=len(self._events) + 1,
            message=message,
            payload=dict(payload or {}),
        )
        self._events.append(event)
        return event

    def emit(
        self,
        event_type: ProgressEventType,
        message: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> ProgressEvent:
        """Emit an informational event without changing the current workflow state."""
        event = ProgressEvent(
            job_id=self.job_id,
            event_type=event_type,
            state=self.state,
            sequence=len(self._events) + 1,
            message=message,
            payload=dict(payload or {}),
        )
        self._events.append(event)
        return event
