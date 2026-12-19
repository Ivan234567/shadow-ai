"""Guarded Windows executor for validated Live mouse/keyboard actions.

``WindowsExecutor`` implements the synchronous ``LiveExecutor`` protocol from
``executor.py``.  It dispatches exactly one already-confirmed action, uses no
clipboard, generates no code, and never retries an input operation.

Construction::

    WindowsExecutor(monitor, *, backend=None, dry_run=False, id_factory=None)

``monitor`` is a mapping with ``left``/``top``/``width``/``height`` (``x/y``
is accepted by the shared mapper), a geometry object, or a callable returning
such a monitor.  A callable is resolved once for each click/scroll action so
the caller can supply fresh geometry after display changes.  Coordinates use
``actions.to_pixels``: normalized 0..1000 inclusive, physical pixels on that
monitor, including negative virtual-desktop origins.  A scroll without a
point targets the monitor centre.  Type and key actions do not need a monitor.

``backend`` is injectable and must provide ``move_to``, ``click``, ``scroll``,
``type_text``, ``press_key``, ``key_down``, ``key_up`` and
``release_modifiers``.  Unit tests pass a recorder; the real
``SendInputBackend`` is constructed lazily by default and none of its Win32
code runs in unit tests.  ``dry_run=True`` validates and resolves coordinates
but never calls a backend.  ``id_factory`` can make record IDs deterministic.

Supported action classes are ``ClickAction``, ``ScrollAction``, ``TypeAction``
and ``PressKeyAction``.  Wait and Finish must be handled by the engine; they
and any unknown object return a structured ``ok=False`` result.  Backend,
monitor and coordinate failures are also returned as ``ok=False`` with a
short human-readable detail; programmer errors in construction (bad monitor
source, incomplete backend, invalid dry_run flag) raise ``TypeError`` or
``ValueError``.  Results contain ``ok``, ``detail``, unique ``action_id``,
``sequence``, ``action_type``, ``summary``, ``requires_confirmation``,
``action`` and ``dry_run``.  ``records`` is a deep-copied tuple snapshot.

The executor serializes calls.  It does not itself confirm actions, verify
the foreground window, or undo effects: those remain engine/gate duties.
"""

from __future__ import annotations

import copy
import threading
import uuid
from collections.abc import Callable, Mapping
from typing import Any, Protocol, runtime_checkable

from ...platform.windows.inject import WHEEL_DELTA, utf16_code_units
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
    to_pixels,
)

__all__ = [
    "WindowsExecutor",
    "WindowsInputBackend",
    "WHEEL_DELTA",
    "utf16_code_units",
]

_SUPPORTED = (ClickAction, ScrollAction, TypeAction, PressKeyAction)
_REQUIRED_BACKEND_METHODS = (
    "move_to", "click", "scroll", "type_text", "press_key",
    "key_down", "key_up", "release_modifiers",
)
_DETAIL_LIMIT = 500


@runtime_checkable
class WindowsInputBackend(Protocol):
    """Input primitives consumed by :class:`WindowsExecutor`.

    Coordinates and wheel deltas are physical values already validated by the
    executor.  ``key_down``/``key_up`` receive lowercase modifier names
    (``ctrl``, ``alt``, ``shift``); ``press_key`` receives one non-modifier
    key token.  Implementations must be synchronous and must not use the
    clipboard.  ``release_modifiers`` is a best-effort cleanup hook.
    """

    def move_to(self, x: int, y: int) -> None:
        """Move the pointer to physical desktop coordinates."""
        ...

    def click(self, button: str) -> None:
        """Press and release ``left`` or ``right`` at the current pointer."""
        ...

    def scroll(self, delta: int) -> None:
        """Send a signed wheel delta (multiples of ``WHEEL_DELTA``)."""
        ...

    def type_text(self, text: str) -> None:
        """Type Unicode text without using the clipboard."""
        ...

    def press_key(self, key: str) -> None:
        """Press and release one non-modifier key token."""
        ...

    def key_down(self, key: str) -> None:
        """Hold a modifier key."""
        ...

    def key_up(self, key: str) -> None:
        """Release a modifier key."""
        ...

    def release_modifiers(self) -> None:
        """Best-effort release of ctrl, alt and shift."""
        ...


def _default_backend() -> WindowsInputBackend:
    from ...platform.windows.inject import SendInputBackend

    return SendInputBackend()


def _describe_error(error: BaseException) -> str:
    message = " ".join(str(error).split())
    text = f"{type(error).__name__}: {message}" if message else type(error).__name__
    return text[:300]


class WindowsExecutor:
    """Single-action Win32 backend facade with no implicit OS fallback."""

    def __init__(
        self,
        monitor: Any,
        *,
        backend: WindowsInputBackend | None = None,
        dry_run: bool = False,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        if monitor is None:
            raise ValueError("monitor is required")
        if not callable(monitor) and not isinstance(monitor, Mapping) and not any(
            hasattr(monitor, name) for name in ("left", "x", "bounds")
        ):
            raise TypeError("monitor must be a mapping, geometry object or callable")
        if not isinstance(dry_run, bool):
            raise TypeError("dry_run must be a bool")
        if id_factory is not None and not callable(id_factory):
            raise TypeError("id_factory must be callable or None")
        if backend is not None:
            self._validate_backend(backend)
        self._monitor = monitor
        self._dry_run = dry_run
        self._id_factory = id_factory or (lambda: f"act-{uuid.uuid4().hex}")
        if backend is not None:
            self._backend: WindowsInputBackend | None = backend
        elif dry_run:
            self._backend = None
        else:
            self._backend = _default_backend()
            self._validate_backend(self._backend)
        self._lock = threading.RLock()
        self._records: list[dict[str, Any]] = []
        self._seen_ids: set[str] = set()

    @staticmethod
    def _validate_backend(backend: Any) -> None:
        missing = [
            method for method in _REQUIRED_BACKEND_METHODS
            if not callable(getattr(backend, method, None))
        ]
        if missing:
            raise TypeError(
                "backend is missing method(s): " + ", ".join(missing)
            )

    def _new_action_id(self) -> str:
        action_id = self._id_factory()
        if not isinstance(action_id, str) or not action_id:
            raise ValueError("id_factory must return a non-empty string")
        if action_id in self._seen_ids:
            raise ValueError(f"id_factory returned duplicate action id: {action_id!r}")
        return action_id

    def _current_monitor(self) -> Any:
        monitor = self._monitor() if callable(self._monitor) else self._monitor
        if monitor is None:
            raise ValueError("monitor resolver returned no geometry")
        return monitor

    def _point(self, action: ClickAction | ScrollAction) -> tuple[int, int]:
        monitor = self._current_monitor()
        if isinstance(action, ScrollAction) and action.x is None:
            # Normalized centre maps through the same inclusive endpoints as
            # every other point, including odd/even monitor dimensions.
            probe = ScrollAction(
                amount=action.amount, x=500.0, y=500.0
            )
            point = to_pixels(probe, monitor)
        else:
            point = to_pixels(action, monitor)
        if point is None:  # defensive: only a coordinate-less scroll returns None
            raise ValueError("action point could not be resolved")
        return point

    def _result(
        self,
        action: Any,
        *,
        action_id: str,
        sequence: int,
        ok: bool,
        detail: str,
    ) -> dict[str, Any]:
        summary = ""
        action_dict: dict[str, Any] = {}
        needs_confirmation = False
        if isinstance(action, (*_SUPPORTED, WaitAction, FinishAction)):
            try:
                summary = summarize_action(action)
                action_dict = action.to_dict()
                needs_confirmation = requires_confirmation(action)
            except (TypeError, ValueError):
                pass
        action_type = getattr(action, "type", None)
        if not isinstance(action_type, str) or not action_type:
            action_type = type(action).__name__
        return {
            "ok": bool(ok),
            "detail": detail[:_DETAIL_LIMIT],
            "action_id": action_id,
            "sequence": sequence,
            "action_type": action_type,
            "summary": summary,
            "requires_confirmation": needs_confirmation,
            "action": copy.deepcopy(action_dict),
            "dry_run": self._dry_run,
        }

    def _succeed(
        self, action: LiveAction, action_id: str, sequence: int, detail: str
    ) -> dict[str, Any]:
        return self._result(
            action, action_id=action_id, sequence=sequence, ok=True, detail=detail
        )

    def _fail(
        self, action: Any, action_id: str, sequence: int, detail: str
    ) -> dict[str, Any]:
        return self._result(
            action, action_id=action_id, sequence=sequence, ok=False, detail=detail
        )

    def execute(self, action: LiveAction) -> dict[str, Any]:
        """Validate and dispatch one action, returning a JSON-friendly result."""

        with self._lock:
            action_id = self._new_action_id()
            sequence = len(self._records) + 1
            result = self._execute_locked(action, action_id, sequence)
            self._seen_ids.add(action_id)
            self._records.append(copy.deepcopy(result))
            return copy.deepcopy(result)

    def _execute_locked(
        self, action: Any, action_id: str, sequence: int
    ) -> dict[str, Any]:
        if isinstance(action, WaitAction):
            return self._fail(
                action, action_id, sequence,
                "Wait actions are handled by LiveEngine and must not reach WindowsExecutor.",
            )
        if isinstance(action, FinishAction):
            return self._fail(
                action, action_id, sequence,
                "Finish actions are handled by LiveEngine and must not reach WindowsExecutor.",
            )
        if not isinstance(action, _SUPPORTED):
            return self._fail(
                action, action_id, sequence,
                "WindowsExecutor accepts only validated click, scroll, type and press_key actions.",
            )
        if isinstance(action, ClickAction):
            return self._click(action, action_id, sequence)
        if isinstance(action, ScrollAction):
            return self._scroll(action, action_id, sequence)
        if isinstance(action, TypeAction):
            return self._type(action, action_id, sequence)
        return self._press(action, action_id, sequence)

    def _click(
        self, action: ClickAction, action_id: str, sequence: int
    ) -> dict[str, Any]:
        try:
            x, y = self._point(action)
        except Exception as error:
            return self._fail(
                action, action_id, sequence,
                f"Monitor or coordinate error: {_describe_error(error)}",
            )
        description = f"click {action.button} at ({x}, {y})"
        if self._dry_run:
            return self._succeed(
                action, action_id, sequence,
                f"Dry run: would {description}.",
            )
        assert self._backend is not None
        try:
            self._backend.move_to(x, y)
            self._backend.click(action.button)
        except Exception as error:
            return self._fail(
                action, action_id, sequence,
                f"Input backend failed while clicking: {_describe_error(error)}",
            )
        return self._succeed(
            action, action_id, sequence,
            f"Clicked {action.button} at ({x}, {y}).",
        )

    def _scroll(
        self, action: ScrollAction, action_id: str, sequence: int
    ) -> dict[str, Any]:
        try:
            x, y = self._point(action)
        except Exception as error:
            return self._fail(
                action, action_id, sequence,
                f"Monitor or coordinate error: {_describe_error(error)}",
            )
        delta = action.amount * WHEEL_DELTA
        direction = "up" if action.amount > 0 else "down"
        description = (
            f"scroll {direction} {abs(action.amount)} "
            f"({abs(delta)} wheel units) at ({x}, {y})"
        )
        if self._dry_run:
            return self._succeed(
                action, action_id, sequence,
                f"Dry run: would {description}.",
            )
        assert self._backend is not None
        try:
            self._backend.move_to(x, y)
            self._backend.scroll(delta)
        except Exception as error:
            return self._fail(
                action, action_id, sequence,
                f"Input backend failed while scrolling: {_describe_error(error)}",
            )
        return self._succeed(
            action, action_id, sequence,
            f"Scrolled {direction} {abs(action.amount)} at ({x}, {y}).",
        )

    def _type(
        self, action: TypeAction, action_id: str, sequence: int
    ) -> dict[str, Any]:
        try:
            units = utf16_code_units(action.text)
        except Exception as error:
            return self._fail(
                action, action_id, sequence,
                f"Text encoding failed: {_describe_error(error)}",
            )
        description = (
            f"type {len(action.text)} characters ({len(units)} UTF-16 code units)"
        )
        if self._dry_run:
            return self._succeed(
                action, action_id, sequence,
                f"Dry run: would {description}.",
            )
        assert self._backend is not None
        try:
            self._backend.type_text(action.text)
        except Exception as error:
            # Do not include arbitrary backend message: a bad adapter could
            # echo the typed text into logs.
            return self._fail(
                action, action_id, sequence,
                "Input backend failed while typing "
                f"({type(error).__name__}).",
            )
        return self._succeed(
            action, action_id, sequence,
            f"Typed {len(action.text)} characters ({len(units)} UTF-16 code units).",
        )

    def _press(
        self, action: PressKeyAction, action_id: str, sequence: int
    ) -> dict[str, Any]:
        description = f"press key {action.key}"
        if self._dry_run:
            return self._succeed(
                action, action_id, sequence,
                f"Dry run: would {description}.",
            )
        assert self._backend is not None
        try:
            self._press_chord(action.key)
        except Exception as error:
            return self._fail(
                action, action_id, sequence,
                f"Input backend failed while pressing key: {_describe_error(error)}",
            )
        return self._succeed(action, action_id, sequence, f"Pressed key {action.key}.")

    def _press_chord(self, key: str) -> None:
        """Press modifiers, final key, then release modifiers in reverse.

        On any failure, already-pressed modifiers are released in reverse and
        ``release_modifiers`` is called as a belt-and-braces cleanup for a
        backend that failed partway through ``key_down``.  Cleanup failures
        never hide the original failure.
        """

        assert self._backend is not None
        backend = self._backend
        parts = key.split("+")
        modifiers, final = parts[:-1], parts[-1]
        if not modifiers:
            backend.press_key(final)
            return

        pressed: list[str] = []
        failure: BaseException | None = None
        try:
            for modifier in modifiers:
                backend.key_down(modifier)
                pressed.append(modifier)
            backend.press_key(final)
        except BaseException as error:
            failure = error

        cleanup_error: Exception | None = None
        for modifier in reversed(pressed):
            try:
                backend.key_up(modifier)
            except Exception as error:
                if cleanup_error is None:
                    cleanup_error = error
        if failure is not None or cleanup_error is not None:
            try:
                backend.release_modifiers()
            except Exception as error:
                if cleanup_error is None:
                    cleanup_error = error

        if failure is not None:
            raise failure
        if cleanup_error is not None:
            raise cleanup_error

    @property
    def records(self) -> tuple[dict[str, Any], ...]:
        """Return a deep-copied snapshot of all execution results."""

        with self._lock:
            return tuple(copy.deepcopy(record) for record in self._records)
