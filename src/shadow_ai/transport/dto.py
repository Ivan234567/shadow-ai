"""JSON representations of control snapshots and events."""

from __future__ import annotations

from typing import Any

from ..agent import (
    AgentError,
    AgentEvent,
    AgentSnapshot,
    StateChanged,
    TextDelta,
)


def snapshot_to_dict(snapshot: AgentSnapshot) -> dict[str, Any]:
    session = None
    if snapshot.session is not None:
        session = {
            "id": snapshot.session.id,
            "kind": snapshot.session.kind.value,
            "started_at": snapshot.session.started_at.isoformat(),
        }

    review = None
    if snapshot.review is not None:
        review = {
            "id": snapshot.review.id,
            "summary": snapshot.review.summary,
        }

    return {
        "revision": snapshot.revision,
        "state": snapshot.state.value,
        "session": session,
        "review": review,
    }


def event_to_sse(event: AgentEvent) -> tuple[str, dict[str, Any]]:
    if isinstance(event, StateChanged):
        return "state_changed", {
            "type": "state_changed",
            "sequence": event.sequence,
            "snapshot": snapshot_to_dict(event.snapshot),
        }
    if isinstance(event, TextDelta):
        return "text_delta", {
            "type": "text_delta",
            "sequence": event.sequence,
            "text": event.text,
        }
    if isinstance(event, AgentError):
        return "agent_error", {
            "type": "agent_error",
            "sequence": event.sequence,
            "code": event.code,
            "message": event.message,
            "retryable": event.retryable,
        }
    raise TypeError(f"unsupported event: {event!r}")
