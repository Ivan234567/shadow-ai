"""Thread-safe, UI-independent session state machine.

No capture, model, HUD or storage lives here. The real agent will call the
local methods for review and status events; a transport will expose only the
ControlPort subset to the UI.
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timezone
from typing import Callable

from .contracts import (
    AgentError,
    AgentEvent,
    AgentSnapshot,
    AgentState,
    ControlError,
    ControlErrorCode,
    EventListener,
    ReviewRequest,
    SessionInfo,
    SessionKind,
    StateChanged,
    TextDelta,
)

logger = logging.getLogger(__name__)

Clock: Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _new_session_id() -> str:
    return f"session_{uuid.uuid4().hex}"


def _new_review_id() -> str:
    return f"review_{uuid.uuid4().hex}"


_ACTIVE_STATES = frozenset(
    {AgentState.RECORDING, AgentState.RUNNING, AgentState.LIVE}
)
_START_STATES = {
    SessionKind.RECORDING: AgentState.RECORDING,
    SessionKind.RUN: AgentState.RUNNING,
    SessionKind.LIVE: AgentState.LIVE,
}


class SessionController:
    """One active control session per agent instance.

    Callbacks run synchronously while the controller lock is held. A callback
    must be quick and must not perform blocking I/O; a transport should enqueue
    events for its own writer. The lock is re-entrant, so a callback may call
    ``snapshot()`` safely.
    """

    def __init__(
        self,
        *,
        clock: Clock = _utc_now,
        session_id_factory: Callable[[], str] = _new_session_id,
        review_id_factory: Callable[[], str] = _new_review_id,
    ) -> None:
        self._lock = threading.RLock()
        self._state = AgentState.IDLE
        self._session: SessionInfo | None = None
        self._review: ReviewRequest | None = None
        self._resume_state: AgentState | None = None
        self._review_return_state: AgentState | None = None
        self._revision = 0
        self._listeners: list[EventListener] = []
        self._clock = clock
        self._session_id_factory = session_id_factory
        self._review_id_factory = review_id_factory

    # ------------------------------------------------------------------ reads
    def snapshot(self) -> AgentSnapshot:
        with self._lock:
            return self._snapshot_locked()

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._listeners.remove(listener)
                except ValueError:
                    pass

        return unsubscribe

    # --------------------------------------------------------------- commands
    def start(self, kind: SessionKind) -> AgentSnapshot:
        if not isinstance(kind, SessionKind):
            raise ControlError(
                ControlErrorCode.INVALID_REQUEST, "unknown session kind"
            )

        with self._lock:
            if self._state is not AgentState.IDLE:
                raise self._invalid_state("start requires an idle agent")

            session = SessionInfo(
                id=self._session_id_factory(),
                kind=kind,
                started_at=self._clock(),
            )
            self._session = session
            self._state = _START_STATES[kind]
            self._review = None
            self._resume_state = None
            self._review_return_state = None
            return self._publish_state_locked()

    def pause(self) -> AgentSnapshot:
        with self._lock:
            if self._state is AgentState.PAUSED:
                return self._snapshot_locked()
            if self._state not in _ACTIVE_STATES:
                raise self._invalid_state("pause requires an active session")

            self._resume_state = self._state
            self._state = AgentState.PAUSED
            return self._publish_state_locked()

    def resume(self) -> AgentSnapshot:
        with self._lock:
            if self._state is not AgentState.PAUSED:
                raise self._invalid_state("resume requires a paused session")
            if self._resume_state is None:
                raise self._invalid_state("the paused session has no resume state")

            self._state = self._resume_state
            self._resume_state = None
            return self._publish_state_locked()

    def stop(self) -> AgentSnapshot:
        """Stop the active session, or acknowledge an already stopped agent.

        Stop is intentionally idempotent. It works while paused or waiting for
        review without requiring the UI to know the previous state.
        """
        with self._lock:
            if self._state in (AgentState.IDLE, AgentState.STOPPED):
                return self._snapshot_locked()

            self._state = AgentState.STOPPED
            self._resume_state = None
            self._review = None
            self._review_return_state = None
            return self._publish_state_locked()

    def reset(self) -> AgentSnapshot:
        """Clear a finished session. Idle is a harmless no-op."""
        with self._lock:
            if self._state is AgentState.IDLE:
                return self._snapshot_locked()
            if self._state is not AgentState.STOPPED:
                raise self._invalid_state("reset requires a stopped session")

            self._state = AgentState.IDLE
            self._session = None
            self._review = None
            self._resume_state = None
            self._review_return_state = None
            return self._publish_state_locked()

    # ------------------------------------------------------- local-agent only
    def request_review(self, summary: str) -> AgentSnapshot:
        """Enter Reviewing. Only the local agent, not the UI, calls this."""
        if not isinstance(summary, str) or not summary.strip():
            raise ControlError(
                ControlErrorCode.INVALID_REQUEST,
                "review summary must not be empty",
            )

        with self._lock:
            if self._state not in (AgentState.RUNNING, AgentState.LIVE):
                raise self._invalid_state(
                    "review requires a running or live session"
                )

            self._review_return_state = self._state
            self._review = ReviewRequest(
                id=self._review_id_factory(), summary=summary.strip()
            )
            self._state = AgentState.REVIEWING
            return self._publish_state_locked()

    def confirm_review(self, review_id: str) -> AgentSnapshot:
        """Resolve a pending review from a trusted local surface."""
        with self._lock:
            self._check_review_locked(review_id)
            return_state = self._review_return_state
            assert return_state is not None
            self._state = return_state
            self._review = None
            self._review_return_state = None
            return self._publish_state_locked()

    def cancel_review(self, review_id: str) -> AgentSnapshot:
        """Cancel a pending action without stopping the whole session."""
        with self._lock:
            self._check_review_locked(review_id)
            return_state = self._review_return_state
            assert return_state is not None
            self._state = return_state
            self._review = None
            self._review_return_state = None
            return self._publish_state_locked()

    def publish_text(self, text: str) -> None:
        if not isinstance(text, str):
            raise ControlError(
                ControlErrorCode.INVALID_REQUEST, "text must be a string"
            )
        with self._lock:
            self._revision += 1
            self._emit_locked(TextDelta(sequence=self._revision, text=text))

    def publish_error(
        self, code: str, message: str, *, retryable: bool = False
    ) -> None:
        if not isinstance(code, str) or not code or not isinstance(message, str):
            raise ControlError(
                ControlErrorCode.INVALID_REQUEST,
                "an error needs a code and a message",
            )
        with self._lock:
            self._revision += 1
            self._emit_locked(
                AgentError(
                    sequence=self._revision,
                    code=code,
                    message=message,
                    retryable=retryable,
                )
            )

    # ---------------------------------------------------------------- internals
    def _snapshot_locked(self) -> AgentSnapshot:
        return AgentSnapshot(
            revision=self._revision,
            state=self._state,
            session=self._session,
            review=self._review,
        )

    def _invalid_state(self, message: str) -> ControlError:
        return ControlError(
            ControlErrorCode.INVALID_STATE,
            f"{message} (current state: {self._state.value})",
        )

    def _publish_state_locked(self) -> AgentSnapshot:
        self._revision += 1
        snapshot = self._snapshot_locked()
        self._emit_locked(StateChanged(sequence=self._revision, snapshot=snapshot))
        return snapshot

    def _emit_locked(self, event: AgentEvent) -> None:
        # A slow or broken subscriber must not roll back an already committed
        # state transition. Writers receive events synchronously and must
        # enqueue rather than block.
        for listener in tuple(self._listeners):
            try:
                listener(event)
            except Exception:
                logger.exception(
                    "control event listener failed at revision %s", self._revision
                )

    def _check_review_locked(self, review_id: str) -> None:
        if self._state is not AgentState.REVIEWING or self._review is None:
            raise self._invalid_state("no review is pending")
        if self._review.id != review_id:
            raise ControlError(
                ControlErrorCode.REVIEW_MISMATCH,
                "the review id does not match the pending review",
            )
        if self._review_return_state not in (
            AgentState.RUNNING,
            AgentState.LIVE,
        ):
            raise self._invalid_state("the pending review has no return state")
