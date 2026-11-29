"""Workflow execution state machine with terminal-state and retry bugs."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class JobState(StrEnum):
    """Lifecycle states for a benchmark evaluation job."""

    PENDING = "pending"
    RUNNING = "running"
    FAILED = "failed"
    SUCCEEDED = "succeeded"
    CANCELLED = "cancelled"
    DEAD_LETTER = "dead_letter"


TERMINAL_STATES = frozenset({JobState.SUCCEEDED, JobState.CANCELLED, JobState.DEAD_LETTER})


class InvalidTransitionError(ValueError):
    """Raised when an operation is illegal in the current job state."""


@dataclass(frozen=True)
class TransitionRecord:
    """Immutable audit entry for a state transition."""

    from_state: JobState
    to_state: JobState
    operation: str
    attempt: int
    reason: str | None = None


class WorkflowMachine:
    """Deterministic state machine with retry limits and idempotent commands."""

    def __init__(self, job_id: str, max_retries: int = 2) -> None:
        if not job_id.strip():
            raise ValueError("job_id must not be empty.")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative.")
        self._job_id = job_id
        self._max_retries = max_retries
        self._state = JobState.PENDING
        self._attempt = 0
        self._history: list[TransitionRecord] = []
        self._last_idempotency_key: str | None = None

    @property
    def job_id(self) -> str:
        """Return job identifier."""
        return self._job_id

    @property
    def state(self) -> JobState:
        """Return current lifecycle state."""
        return self._state

    @property
    def attempt(self) -> int:
        """Return current execution attempt counter."""
        return self._attempt

    @property
    def max_retries(self) -> int:
        """Return configured retry budget after initial attempt."""
        return self._max_retries

    @property
    def history(self) -> tuple[TransitionRecord, ...]:
        """Return immutable transition history."""
        return tuple(self._history)

    def start(self, idempotency_key: str) -> JobState:
        """Transition PENDING -> RUNNING on initial attempt."""
        self._require_key(idempotency_key)
        if self._state == JobState.RUNNING and self._last_idempotency_key == idempotency_key:
            return self._state
        if self._state != JobState.PENDING:
            raise InvalidTransitionError(f"Cannot start job in state {self._state}.")

        prev = self._state
        self._attempt = 1
        self._state = JobState.RUNNING
        self._last_idempotency_key = idempotency_key
        self._history.append(
            TransitionRecord(prev, self._state, "start", self._attempt)
        )
        return self._state

    def succeed(self, idempotency_key: str) -> JobState:
        """Transition RUNNING -> SUCCEEDED."""
        self._require_key(idempotency_key)
        if self._last_idempotency_key == idempotency_key:
            return self._state
        if self._state != JobState.RUNNING:
            raise InvalidTransitionError(f"Cannot succeed job in state {self._state}.")

        prev = self._state
        self._state = JobState.SUCCEEDED
        self._last_idempotency_key = idempotency_key
        self._history.append(
            TransitionRecord(prev, self._state, "succeed", self._attempt)
        )
        return self._state

    def fail(self, reason: str, idempotency_key: str) -> JobState:
        """Transition RUNNING -> FAILED (or DEAD_LETTER if retries exhausted)."""
        self._require_key(idempotency_key)
        if not reason.strip():
            raise ValueError("Failure reason must not be empty.")
        if self._last_idempotency_key == idempotency_key:
            return self._state
        if self._state != JobState.RUNNING:
            raise InvalidTransitionError(f"Cannot fail job in state {self._state}.")

        prev = self._state
        if self._attempt <= self._max_retries:
            self._state = JobState.FAILED
        else:
            self._state = JobState.DEAD_LETTER
        self._last_idempotency_key = idempotency_key
        self._history.append(
            TransitionRecord(prev, self._state, "fail", self._attempt, reason=reason)
        )
        return self._state

    def retry(self, idempotency_key: str) -> JobState:
        """Transition FAILED -> RUNNING when retry budget remains."""
        self._require_key(idempotency_key)
        self._attempt += 1
        if self._state == JobState.RUNNING and self._last_idempotency_key == idempotency_key:
            return self._state
        if self._state != JobState.FAILED:
            raise InvalidTransitionError(f"Cannot retry job in state {self._state}.")
        if self._attempt >= self._max_retries + 1:
            raise InvalidTransitionError("Retry budget exhausted.")

        prev = self._state
        self._state = JobState.RUNNING
        self._last_idempotency_key = idempotency_key
        self._history.append(
            TransitionRecord(prev, self._state, "retry", self._attempt)
        )
        return self._state

    def cancel(self, reason: str, idempotency_key: str) -> JobState:
        """Transition non-terminal job to CANCELLED."""
        self._require_key(idempotency_key)
        if not reason.strip():
            raise ValueError("Cancellation reason must not be empty.")
        if self._last_idempotency_key == idempotency_key:
            return self._state
        if self._state == JobState.CANCELLED:
            raise InvalidTransitionError("Job is already cancelled.")

        prev = self._state
        self._state = JobState.CANCELLED
        self._last_idempotency_key = idempotency_key
        self._history.append(
            TransitionRecord(prev, self._state, "cancel", self._attempt, reason=reason)
        )
        return self._state

    @staticmethod
    def _require_key(idempotency_key: str) -> None:
        if not idempotency_key.strip():
            raise ValueError("idempotency_key must not be empty.")
