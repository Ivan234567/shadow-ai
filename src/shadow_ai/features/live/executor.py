"""Execution boundary and side-effect-free executor for Live actions.

This first slice deliberately ships only a dry-run implementation.  It does
not import an automation library, capture the screen, or inject input.
"""

from __future__ import annotations

import copy
import threading
import uuid
from typing import Any, Callable, Protocol, runtime_checkable

from .actions import (
    ClickAction,
    FinishAction,
    LiveAction,
    PressKeyAction,
    ScrollAction,
    TypeAction,
    WaitAction,
    requires_confirmation,
    summarize_action,
)

__all__ = ["LiveExecutor", "DryRunExecutor"]

_DRY_RUN_DETAIL = (
    "Dry run: action recorded; no operating-system input or capture was performed."
)


@runtime_checkable
class LiveExecutor(Protocol):
    """Synchronous, single-action execution boundary.

    The engine validates and gates an action, including local confirmation,
    before calling :meth:`execute`.  Implementations return a JSON-friendly
    mapping with at least ``ok``, ``detail`` and a unique ``action_id``.  They
    must not dispatch another action, retry, or interpret model prose.
    A real implementation must release held inputs before returning.
    """

    def execute(self, action: LiveAction) -> dict[str, Any]:
        """Dispatch exactly one already-approved action."""
        ...


class DryRunExecutor:
    """Record actions without touching the operating system.

    ``records`` is a snapshot (tuple of deep-copied dicts) of JSON-friendly
    results in call order.  IDs default to random UUIDs; tests can inject an
    ``id_factory`` for repeatable records.  Recorded IDs must be unique.
    """

    def __init__(self, *, id_factory: Callable[[], str] | None = None) -> None:
        self._id_factory = id_factory or (lambda: f"act-{uuid.uuid4().hex}")
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._seen_ids: set[str] = set()

    def execute(self, action: LiveAction) -> dict[str, Any]:
        """Return an ``ok`` result and append it to the call log."""

        if not isinstance(
            action,
            (
                ClickAction,
                ScrollAction,
                TypeAction,
                PressKeyAction,
                WaitAction,
                FinishAction,
            ),
        ):
            raise TypeError("expected a validated Live action")

        with self._lock:
            action_id = self._id_factory()
            if not isinstance(action_id, str) or not action_id:
                raise ValueError("id_factory must return a non-empty string")
            if action_id in self._seen_ids:
                raise ValueError(f"id_factory returned duplicate action id: {action_id!r}")
            sequence = len(self._records) + 1
            result = {
                "ok": True,
                "detail": _DRY_RUN_DETAIL,
                "action_id": action_id,
                "sequence": sequence,
                "action_type": action.type,
                "action": action.to_dict(),
                "summary": summarize_action(action),
                "requires_confirmation": requires_confirmation(action),
                "dry_run": True,
            }
            self._seen_ids.add(action_id)
            self._records.append(result)
            return copy.deepcopy(result)

    @property
    def records(self) -> tuple[dict[str, Any], ...]:
        """Return an immutable snapshot of all recorded results."""

        with self._lock:
            return tuple(copy.deepcopy(record) for record in self._records)
