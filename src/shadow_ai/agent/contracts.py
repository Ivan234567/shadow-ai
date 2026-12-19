"""UI-facing control contract for a local Shadow AI agent.

The controller owns this state; transport and UI observe snapshots and events.
Review confirmation is deliberately not part of ControlPort: it belongs to a
local, trusted surface, not to the general UI command channel.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Callable, Protocol, TypeAlias


class SessionKind(StrEnum):
    RECORDING = "recording"
    RUN = "run"
    LIVE = "live"


class AgentState(StrEnum):
    IDLE = "idle"
    RECORDING = "recording"
    RUNNING = "running"
    LIVE = "live"
    PAUSED = "paused"
    REVIEWING = "reviewing"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class SessionInfo:
    id: str
    kind: SessionKind
    started_at: datetime


@dataclass(frozen=True, slots=True)
class ReviewRequest:
    id: str
    summary: str


@dataclass(frozen=True, slots=True)
class AgentSnapshot:
    """A point-in-time state that a UI can render without querying internals."""

    revision: int
    state: AgentState
    session: SessionInfo | None = None
    review: ReviewRequest | None = None


@dataclass(frozen=True, slots=True)
class StateChanged:
    sequence: int
    snapshot: AgentSnapshot


@dataclass(frozen=True, slots=True)
class TextDelta:
    sequence: int
    text: str


@dataclass(frozen=True, slots=True)
class AgentError:
    sequence: int
    code: str
    message: str
    retryable: bool = False


AgentEvent: TypeAlias = StateChanged | TextDelta | AgentError
EventListener: TypeAlias = Callable[[AgentEvent], None]


class ControlErrorCode(StrEnum):
    INVALID_STATE = "invalid_state"
    INVALID_REQUEST = "invalid_request"
    REVIEW_MISMATCH = "review_mismatch"


class ControlError(Exception):
    """A refused command with a stable, transport-friendly code."""

    def __init__(self, code: ControlErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ControlPort(Protocol):
    """The commands a UI/transport may use. It cannot confirm a review."""

    def snapshot(self) -> AgentSnapshot:
        ...

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        ...

    def start(self, kind: SessionKind) -> AgentSnapshot:
        ...

    def pause(self) -> AgentSnapshot:
        ...

    def resume(self) -> AgentSnapshot:
        ...

    def stop(self) -> AgentSnapshot:
        ...

    def reset(self) -> AgentSnapshot:
        ...
