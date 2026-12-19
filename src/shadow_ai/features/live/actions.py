"""Typed, validated actions and the model-facing JSON grammar for Live.

This module contains no capture or input code.  It defines the small boundary
between an untrusted model reply and a future executor.

Live actions are flat JSON objects.  Extra fields are rejected, allowing lists
and nested objects are not used, and coordinates are relative to the captured
monitor rather than to the virtual desktop:

* click:      {"type":"click", "x":500, "y":500, "button":"left"}
              x/y are numbers in 0..1000; button is optional and is "left" or
              "right" (default "left").
* scroll:     {"type":"scroll", "amount":3}
              {"type":"scroll", "x":500, "y":500, "amount":-2}
              amount is a non-zero integer in -10..10 (positive scrolls up).
              x/y are optional together; both are numbers in 0..1000.
* type:       {"type":"type", "text":"hello"}
              text is a string of 1..2000 characters, including any newlines.
* press_key:  {"type":"press_key", "key":"enter"}
              {"type":"press_key", "key":"ctrl+c"}
              key is one lowercase key name or a '+' separated, lowercased
              combination.  Named keys: enter, escape, tab, backspace, delete,
              space, up, down, left, right, home, end, pageup, pagedown,
              insert, f1..f12.  Modifiers: ctrl, alt, shift.  A modifier may
              be followed by a named key or one ASCII letter/digit.  Letters
              and digits are not valid alone (use type).  win, alt+f4,
              ctrl+shift+escape and ctrl+alt+delete are rejected.
* wait:       {"type":"wait", "ms":250}
              ms is an integer in 50..5000.
* finish:     {"type":"finish", "summary":"Opened the document."}
              summary is a non-empty string after trimming, at most 500
              characters before trimming.

``parse_action`` accepts one object, optionally in a single Markdown code
fence (plain or ``json``), and ignores non-JSON prose around it.  It rejects
duplicate fields, NaN/Infinity, multiple objects, trailing arrays/objects and
any non-object top-level value.  Direct construction of the dataclasses also
validates their invariants.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, TypeAlias

from ...core.geometry import NormalizedPoint, Rect

__all__ = [
    "ActionValidationError",
    "ClickAction",
    "ScrollAction",
    "TypeAction",
    "PressKeyAction",
    "WaitAction",
    "FinishAction",
    "LiveAction",
    "parse_action",
    "requires_confirmation",
    "to_pixels",
    "summarize_action",
    "NORMALIZED_MIN",
    "NORMALIZED_MAX",
    "MIN_WAIT_MS",
    "MAX_WAIT_MS",
    "MIN_SCROLL_AMOUNT",
    "MAX_SCROLL_AMOUNT",
    "MAX_TYPE_CHARS",
    "MAX_SUMMARY_CHARS",
    "ALLOWED_MODIFIERS",
    "ALLOWED_NAMED_KEYS",
]

NORMALIZED_MIN = 0.0
NORMALIZED_MAX = 1000.0
MIN_WAIT_MS = 50
MAX_WAIT_MS = 5000
MIN_SCROLL_AMOUNT = -10
MAX_SCROLL_AMOUNT = 10
MAX_TYPE_CHARS = 2000
MAX_SUMMARY_CHARS = 500
MAX_TARGET_CHARS = 300

ALLOWED_MODIFIERS = frozenset(("ctrl", "alt", "shift"))
ALLOWED_NAMED_KEYS = frozenset(
    (
        "enter", "escape", "tab", "backspace", "delete", "space",
        "up", "down", "left", "right", "home", "end", "pageup", "pagedown",
        "insert", *[f"f{number}" for number in range(1, 13)],
    )
)
_SHORTCUT_KEYS = ALLOWED_NAMED_KEYS | frozenset(
    "abcdefghijklmnopqrstuvwxyz0123456789"
)
_BLOCKED_COMBOS = frozenset(
    (("alt", "f4"), ("ctrl", "shift", "escape"), ("ctrl", "alt", "delete"))
)


class ActionValidationError(ValueError):
    """The model reply is not a valid, safe Live action."""


def _coordinate(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ActionValidationError(f"{label} must be a number in 0..1000")
    if isinstance(value, float) and not math.isfinite(value):
        raise ActionValidationError(f"{label} must be finite")
    if not (NORMALIZED_MIN <= value <= NORMALIZED_MAX):
        raise ActionValidationError(f"{label} must be between 0 and 1000")
    return 0.0 if value == 0 else float(value)


def _integer(value: Any, label: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ActionValidationError(f"{label} must be an integer in {low}..{high}")
    if not (low <= value <= high):
        raise ActionValidationError(f"{label} must be in {low}..{high}")
    return value


def _normalize_key(value: Any) -> str:
    if not isinstance(value, str):
        raise ActionValidationError("press_key.key must be a string")
    raw = value.strip().lower()
    if not raw:
        raise ActionValidationError("press_key.key must not be empty")
    parts = tuple(part.strip() for part in raw.split("+"))
    if len(parts) > 4:
        raise ActionValidationError("press_key.key has too many keys")
    if any(not part for part in parts):
        raise ActionValidationError("press_key.key contains an empty key")

    modifiers, key = parts[:-1], parts[-1]
    if key in ALLOWED_MODIFIERS:
        raise ActionValidationError(
            "press_key.key must end with a non-modifier key"
        )
    if any(part not in ALLOWED_MODIFIERS for part in modifiers):
        raise ActionValidationError(
            "press_key.key may only put ctrl/alt/shift before the final key"
        )
    if len(set(modifiers)) != len(modifiers):
        raise ActionValidationError("press_key.key repeats a modifier")

    allowed_final = _SHORTCUT_KEYS if modifiers else ALLOWED_NAMED_KEYS
    if key not in allowed_final:
        if not modifiers and len(key) == 1 and key.isascii() and key.isalnum():
            raise ActionValidationError(
                "press_key.key: single characters are not allowed as keys; use type"
            )
        raise ActionValidationError(f"press_key.key is not allowed: {key!r}")
    if parts in _BLOCKED_COMBOS:
        raise ActionValidationError(
            f"press_key.key is not allowed: {'+'.join(parts)}"
        )
    return "+".join(parts)


@dataclass(frozen=True, slots=True)
class ClickAction:
    x: float
    y: float
    button: str = "left"
    target: str | None = None
    type: ClassVar[str] = "click"

    def __post_init__(self) -> None:
        object.__setattr__(self, "x", _coordinate(self.x, "click.x"))
        object.__setattr__(self, "y", _coordinate(self.y, "click.y"))
        if self.button not in ("left", "right"):
            raise ActionValidationError("click.button must be 'left' or 'right'")
        if self.target is not None:
            if not isinstance(self.target, str):
                raise ActionValidationError("click.target must be a string")
            target = self.target.strip()
            if len(target) > MAX_TARGET_CHARS:
                raise ActionValidationError(
                    f"click.target must be at most {MAX_TARGET_CHARS} characters"
                )
            object.__setattr__(self, "target", target or None)

    def to_dict(self) -> dict[str, Any]:
        result = {"type": self.type, "x": self.x, "y": self.y, "button": self.button}
        if self.target:
            result["target"] = self.target
        return result


@dataclass(frozen=True, slots=True)
class ScrollAction:
    amount: int
    x: float | None = None
    y: float | None = None
    type: ClassVar[str] = "scroll"

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "amount",
            _integer(self.amount, "scroll.amount", MIN_SCROLL_AMOUNT, MAX_SCROLL_AMOUNT),
        )
        if self.amount == 0:
            raise ActionValidationError("scroll.amount must not be zero")
        if (self.x is None) != (self.y is None):
            raise ActionValidationError("scroll.x and scroll.y must be provided together")
        if self.x is not None:
            object.__setattr__(self, "x", _coordinate(self.x, "scroll.x"))
            object.__setattr__(self, "y", _coordinate(self.y, "scroll.y"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type, "x": self.x, "y": self.y, "amount": self.amount,
        }


@dataclass(frozen=True, slots=True)
class TypeAction:
    text: str
    type: ClassVar[str] = "type"

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ActionValidationError("type.text must be a string")
        if not 1 <= len(self.text) <= MAX_TYPE_CHARS:
            raise ActionValidationError(
                f"type.text must contain 1..{MAX_TYPE_CHARS} characters"
            )

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "text": self.text}


@dataclass(frozen=True, slots=True)
class PressKeyAction:
    key: str
    type: ClassVar[str] = "press_key"

    def __post_init__(self) -> None:
        object.__setattr__(self, "key", _normalize_key(self.key))

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "key": self.key}


@dataclass(frozen=True, slots=True)
class WaitAction:
    ms: int
    type: ClassVar[str] = "wait"

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "ms", _integer(self.ms, "wait.ms", MIN_WAIT_MS, MAX_WAIT_MS)
        )

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "ms": self.ms}


@dataclass(frozen=True, slots=True)
class FinishAction:
    summary: str
    type: ClassVar[str] = "finish"

    def __post_init__(self) -> None:
        if not isinstance(self.summary, str):
            raise ActionValidationError("finish.summary must be a string")
        if len(self.summary) > MAX_SUMMARY_CHARS:
            raise ActionValidationError(
                f"finish.summary must be at most {MAX_SUMMARY_CHARS} characters"
            )
        cleaned = self.summary.strip()
        if not cleaned:
            raise ActionValidationError("finish.summary must not be empty")
        object.__setattr__(self, "summary", cleaned)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "summary": self.summary}


LiveAction: TypeAlias = (
    ClickAction | ScrollAction | TypeAction | PressKeyAction | WaitAction | FinishAction
)

_REQUIRED_FIELDS: dict[str, frozenset[str]] = {
    "click": frozenset(("type", "x", "y")),
    "scroll": frozenset(("type", "amount")),
    "type": frozenset(("type", "text")),
    "press_key": frozenset(("type", "key")),
    "wait": frozenset(("type", "ms")),
    "finish": frozenset(("type", "summary")),
}
_ALLOWED_FIELDS: dict[str, frozenset[str]] = {
    "click": _REQUIRED_FIELDS["click"] | {"button", "target"},
    "scroll": _REQUIRED_FIELDS["scroll"] | {"x", "y"},
    "type": _REQUIRED_FIELDS["type"],
    "press_key": _REQUIRED_FIELDS["press_key"],
    "wait": _REQUIRED_FIELDS["wait"],
    "finish": _REQUIRED_FIELDS["finish"],
}


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ActionValidationError(f"duplicate JSON field: {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ActionValidationError(f"non-finite JSON number is not allowed: {value}")


def _unwrap_fence(text: str) -> str:
    payload = text.strip()
    if not payload:
        raise ActionValidationError("model reply is empty")
    if payload.startswith("```"):
        opening, separator, rest = payload.partition("\n")
        if not separator:
            raise ActionValidationError("Markdown fence must have a newline after its header")
        header = opening.strip().lower()
        language = header[3:].strip() if header.startswith("```") else None
        if language not in ("", "json"):
            raise ActionValidationError("only plain or json Markdown fences are allowed")
        rest = rest.rstrip()
        if not rest.endswith("```"):
            raise ActionValidationError("Markdown fence is not closed")
        payload = rest[:-3].rstrip()
        if "```" in payload:
            raise ActionValidationError("model reply contains more than one Markdown fence")
    elif "```" in payload:
        raise ActionValidationError("a Markdown fence must wrap the whole reply")
    return payload.strip()


def _extract_object(payload: str) -> dict[str, Any]:
    start = payload.find("{")
    if start < 0:
        raise ActionValidationError("model reply does not contain a JSON object")
    prefix = payload[:start].strip()
    if prefix:
        opening = prefix[0]
        ending = prefix.rstrip()[-1]
        if opening in ('"', "'", "[") or ending in ("[", ","):
            raise ActionValidationError("top-level JSON value must be an object")

    decoder = json.JSONDecoder(
        object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant
    )
    try:
        value, end = decoder.raw_decode(payload, start)
    except ActionValidationError:
        raise
    except RecursionError:
        raise ActionValidationError("JSON object is nested too deeply") from None
    except (ValueError, TypeError) as error:
        raise ActionValidationError(f"malformed JSON object: {error}") from None
    if not isinstance(value, dict):
        raise ActionValidationError("top-level JSON value must be an object")

    tail = payload[end:].strip()
    if tail:
        if tail[0] in ",]}\"[{":
            raise ActionValidationError("unexpected JSON data after the action object")
        if "{" in tail:
            raise ActionValidationError("model reply contains more than one JSON object")
    return value


def _from_object(data: dict[str, Any]) -> LiveAction:
    kind = data.get("type")
    if not isinstance(kind, str):
        if "type" not in data:
            raise ActionValidationError("missing required field: 'type'")
        raise ActionValidationError("action.type must be a string")
    if kind not in _ALLOWED_FIELDS:
        raise ActionValidationError(f"unknown action type: {kind!r}")

    fields = set(data)
    extra = fields - _ALLOWED_FIELDS[kind]
    if extra:
        raise ActionValidationError(
            f"unexpected field(s) for {kind}: {', '.join(sorted(extra))}"
        )
    missing = _REQUIRED_FIELDS[kind] - fields
    if missing:
        raise ActionValidationError(
            f"missing required field(s) for {kind}: {', '.join(sorted(missing))}"
        )

    if kind == "click":
        return ClickAction(
            x=data["x"], y=data["y"], button=data.get("button", "left"),
            target=data.get("target"),
        )
    if kind == "scroll":
        return ScrollAction(amount=data["amount"], x=data.get("x"), y=data.get("y"))
    if kind == "type":
        return TypeAction(text=data["text"])
    if kind == "press_key":
        return PressKeyAction(key=data["key"])
    if kind == "wait":
        return WaitAction(ms=data["ms"])
    return FinishAction(summary=data["summary"])


def parse_action(text: str) -> LiveAction:
    """Parse one model reply into a validated Live action.

    Raises:
        ActionValidationError: for malformed/ambiguous JSON, an unknown action,
            disallowed or missing fields, invalid values, or unsafe keys.
        TypeError: if ``text`` is not a string.
    """

    if not isinstance(text, str):
        raise TypeError("model reply must be a string")
    return _from_object(_extract_object(_unwrap_fence(text)))


def requires_confirmation(action: LiveAction) -> bool:
    """Return whether an action can change desktop state.

    Clicking, scrolling, typing and key presses are always considered mutating
    in the first Live slice, even where a particular click may be harmless.
    Waiting and finishing dispatch no input.
    """

    if isinstance(action, (ClickAction, ScrollAction, TypeAction, PressKeyAction)):
        return True
    if isinstance(action, (WaitAction, FinishAction)):
        return False
    raise TypeError("expected a validated Live action")


def _monitor_rect(monitor: Any) -> Rect:
    if monitor is None:
        raise ActionValidationError("monitor geometry is required")
    try:
        if isinstance(monitor, Mapping):
            source: Any = monitor
            if "left" in source and "top" in source:
                left, top = source["left"], source["top"]
            else:
                left, top = source["x"], source["y"]
            width, height = source["width"], source["height"]
        else:
            source = monitor
            if not (hasattr(source, "left") and hasattr(source, "top")):
                if hasattr(source, "bounds"):
                    source = source.bounds
                if hasattr(source, "left") and hasattr(source, "top"):
                    left, top = source.left, source.top
                else:
                    left, top = source.x, source.y
            else:
                left, top = source.left, source.top
            width, height = source.width, source.height
    except (KeyError, AttributeError, TypeError) as error:
        raise ActionValidationError(
            "monitor must expose left/x, top/y, width and height"
        ) from error
    try:
        return Rect(x=left, y=top, width=width, height=height)
    except (TypeError, ValueError) as error:
        raise ActionValidationError(f"invalid monitor geometry: {error}") from None


def to_pixels(
    action: ClickAction | ScrollAction, monitor: Any
) -> tuple[int, int] | None:
    """Map a normalized point to a physical pixel on ``monitor``.

    ``monitor`` may be a mapping or object with ``left``, ``top``, ``width``,
    ``height`` (``x``/``y`` and a ``bounds`` object are accepted too).  Values
    0 and 1000 map to the first and last pixels of the monitor, including for
    monitors with a negative virtual-desktop origin.  Half-way values round
    up consistently with :mod:`shadow_ai.core.geometry`.

    A coordinate-less :class:`ScrollAction` returns ``None``.  Other action
    types have no point and raise :class:`TypeError`.
    """

    if isinstance(action, ScrollAction) and action.x is None:
        return None
    if not isinstance(action, (ClickAction, ScrollAction)):
        raise TypeError("to_pixels requires a click or scroll action")
    bounds = _monitor_rect(monitor)
    assert action.x is not None and action.y is not None
    try:
        point = NormalizedPoint(
            action.x / NORMALIZED_MAX, action.y / NORMALIZED_MAX
        ).to_pixel(bounds)
    except ValueError as error:
        raise ActionValidationError(str(error)) from None
    return point.x, point.y


def _format_number(value: float) -> str:
    text = format(value, ".12g")
    return "0" if text in ("-0", "0") else text


def _coords(action: ClickAction | ScrollAction) -> str:
    if action.x is None or action.y is None:
        return ""
    return f" at ({_format_number(action.x)}, {_format_number(action.y)})"


def summarize_action(action: LiveAction) -> str:
    """Return a deterministic, single-line description for UI and logs.

    The summary of a type action includes a bounded preview of its text, so
    callers must treat summaries as potentially sensitive just like actions.
    """

    if isinstance(action, ClickAction):
        target = f" — {action.target}" if action.target else ""
        return f"Click {action.button}{_coords(action)}{target}"
    if isinstance(action, ScrollAction):
        direction = "up" if action.amount > 0 else "down"
        return f"Scroll {direction} {abs(action.amount)}{_coords(action)}"
    if isinstance(action, TypeAction):
        preview = action.text[:80] + ("…" if len(action.text) > 80 else "")
        encoded = json.dumps(preview, ensure_ascii=False)
        return f"Type text ({len(action.text)} characters): {encoded}"
    if isinstance(action, PressKeyAction):
        return f"Press key {action.key}"
    if isinstance(action, WaitAction):
        return f"Wait {action.ms} ms"
    if isinstance(action, FinishAction):
        return f"Finish: {json.dumps(action.summary, ensure_ascii=False)}"
    raise TypeError("expected a validated Live action")
