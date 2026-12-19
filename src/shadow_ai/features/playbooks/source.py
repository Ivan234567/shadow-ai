"""Load an exact recording and turn observed input into ordered gestures."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..recordings import RECORDING_FORMAT, RECORDING_FORMAT_VERSION

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

_VK_NAMES = {
    8: "Backspace", 9: "Tab", 13: "Enter", 27: "Escape", 32: "Space",
    33: "PageUp", 34: "PageDown", 35: "End", 36: "Home", 37: "Left",
    38: "Up", 39: "Right", 40: "Down", 45: "Insert", 46: "Delete",
    112: "F1", 113: "F2", 114: "F3", 115: "F4", 116: "F5", 117: "F6",
    118: "F7", 119: "F8", 120: "F9", 121: "F10", 122: "F11", 123: "F12",
}
# Left/right Shift, Ctrl and Alt arrive as separate VK codes (160–165) on
# real keyboards; without them they become bogus "press VK164" steps.
_MODIFIER_VKS = {16, 17, 18, 91, 92, 160, 161, 162, 163, 164, 165}
_BUTTON_NAMES = {"left": "левой", "right": "правой", "middle": "средней"}


class PlaybookError(RuntimeError):
    """A local, user-readable error in the playbook pipeline."""


def _read_jsonl(path: Path) -> list[dict]:
    try:
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except (OSError, json.JSONDecodeError):
        raise PlaybookError(f"Не удалось прочитать данные записи: {path.name}") from None


def load_recording(recordings_dir: Path | str, recording_id: str, workspace_id: str | None = None) -> dict:
    if not _SAFE_ID.fullmatch(recording_id):
        raise PlaybookError("Некорректный идентификатор записи")
    root = Path(recordings_dir).resolve()
    directory = (root / recording_id).resolve()
    try:
        directory.relative_to(root)
    except ValueError:
        raise PlaybookError("Некорректный путь записи") from None
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise PlaybookError("Запись не найдена или повреждена") from None
    if manifest.get("format") != RECORDING_FORMAT or manifest.get("version") != RECORDING_FORMAT_VERSION:
        raise PlaybookError("Неподдерживаемый формат записи")
    if workspace_id is not None and manifest.get("workspace_id") != workspace_id:
        raise PlaybookError("Запись не найдена")
    observations = _read_jsonl(directory / "observations.jsonl")
    event_rows = _read_jsonl(directory / "events.jsonl")
    frame_rows = _read_jsonl(directory / "frames.jsonl")
    events = {row.get("sequence"): row for row in event_rows}
    frames = {row.get("id"): row for row in frame_rows}
    return {
        "id": manifest.get("recording_id") or recording_id,
        "directory": directory,
        "manifest": manifest,
        "observations": observations,
        "events": events,
        "frames": frames,
    }


def _key_name(vk: int | None) -> str:
    if vk is None:
        return ""
    if vk in _VK_NAMES:
        return _VK_NAMES[vk]
    if 48 <= vk <= 57:
        return chr(vk)
    if 65 <= vk <= 90:
        return chr(vk)
    return f"VK{vk}"


def _is_control_char(value: str) -> bool:
    return not value or any(ord(ch) < 32 for ch in value)


def _label(gesture: dict) -> str:
    action = gesture["action"]
    if action["type"] == "click":
        return f"Клик {_BUTTON_NAMES.get(action.get('button'), action.get('button', ''))} кнопкой в ({action.get('x')}, {action.get('y')})"
    if action["type"] == "text":
        text = action.get("text", "").replace("\n", "↵")
        return f"Ввод текста: «{text[:120]}»"
    if action["type"] == "key":
        return f"Нажатие {action.get('key')}"
    if action["type"] == "hotkey":
        return "Комбинация " + "+".join(action.get("keys") or [])
    if action["type"] == "scroll":
        return f"Прокрутка на {action.get('delta', 0)}"
    return gesture.get("type", "действие")


def _source(observations: list[dict]) -> dict:
    before = next((item.get("before_frame_id") for item in observations if item.get("before_frame_id")), None)
    after = next(
        (item.get("after_frame_id") for item in reversed(observations) if item.get("after_frame_id")),
        None,
    )
    return {
        "observation_ids": [item.get("id") for item in observations if item.get("id")],
        "before_frame": before,
        "after_frame": after,
    }


def build_gestures(recording: dict) -> list[dict]:
    """Collapse raw input observations into meaningful, ordered gestures."""
    observations = recording["observations"]
    events = recording["events"]
    gestures: list[dict] = []
    consumed: set[int] = set()

    def event_for(item: dict) -> dict:
        return events.get(item.get("event_sequence")) or {}

    def frame_pair(items: list[dict]) -> tuple[str | None, str | None]:
        source = _source(items)
        return source["before_frame"], source["after_frame"]

    def append(gesture: dict, items: list[dict], *, last_ts: int | None = None) -> dict:
        before, after = frame_pair(items)
        gesture.update({
            "id": f"g{len(gestures) + 1:04d}",
            "observation_ids": [item.get("id") for item in items if item.get("id")],
            "before_frame": before,
            "after_frame": after,
            "display_id": items[0].get("display_id") if items else None,
        })
        gesture["label"] = _label(gesture)
        if last_ts is not None:
            gesture["_last_ts"] = last_ts
        gestures.append(gesture)
        return gesture

    index = 0
    while index < len(observations):
        if index in consumed:
            index += 1
            continue
        item = observations[index]
        kind = item.get("kind")
        event = event_for(item)
        if kind in ("mouse_move", "key_up", "button_up"):
            index += 1
            continue

        if kind == "button_down":
            items = [item]
            for following in range(index + 1, min(index + 5, len(observations))):
                candidate = observations[following]
                if candidate.get("kind") != "button_up":
                    continue
                candidate_event = event_for(candidate)
                if candidate_event.get("button") == event.get("button"):
                    consumed.add(following)
                    items.append(candidate)
                    break
            append({
                "type": "click",
                "action": {
                    "type": "click",
                    "button": event.get("button") or "left",
                    "x": item.get("x"),
                    "y": item.get("y"),
                    "display_id": item.get("display_id"),
                },
            }, items)
            index += 1
            continue

        if kind == "wheel":
            items = [item]
            delta = int(event.get("wheel_delta") or 0)
            last_ts = int(item.get("timestamp_ns") or 0)
            following = index + 1
            while following < len(observations):
                candidate = observations[following]
                if candidate.get("kind") != "wheel":
                    break
                if candidate.get("display_id") != item.get("display_id"):
                    break
                gap = int(candidate.get("timestamp_ns") or 0) - last_ts
                if gap > 700_000_000:
                    break
                items.append(candidate)
                delta += int(event_for(candidate).get("wheel_delta") or 0)
                last_ts = int(candidate.get("timestamp_ns") or 0)
                following += 1
            append({
                "type": "scroll",
                "action": {
                    "type": "scroll", "delta": delta,
                    "x": item.get("x"), "y": item.get("y"),
                    "display_id": item.get("display_id"),
                },
            }, items)
            index = following
            continue

        if kind == "key_down":
            vk = event.get("vk")
            if vk in _MODIFIER_VKS:
                index += 1
                continue
            modifiers = [str(modifier).lower() for modifier in (event.get("modifiers") or [])]
            unicode_value = str(event.get("unicode") or "")
            text_modifiers = [modifier for modifier in modifiers if modifier != "shift"]
            if unicode_value and not _is_control_char(unicode_value) and not text_modifiers:
                # Consecutive printable keys form one text gesture if the
                # user did not pause for long and the display stayed the same.
                previous = gestures[-1] if gestures else None
                if (
                    previous
                    and previous["type"] == "text"
                    and previous.get("display_id") == item.get("display_id")
                    and 0 <= int(item.get("timestamp_ns") or 0) - int(previous.get("_last_ts") or 0) <= 1_200_000_000
                ):
                    previous["action"]["text"] += unicode_value
                    previous["observation_ids"].append(item.get("id"))
                    previous["after_frame"] = item.get("after_frame_id") or previous.get("after_frame")
                    previous["_last_ts"] = int(item.get("timestamp_ns") or 0)
                    previous["label"] = _label(previous)
                else:
                    append({
                        "type": "text",
                        "action": {"type": "text", "text": unicode_value},
                    }, [item], last_ts=int(item.get("timestamp_ns") or 0))
            else:
                key = _key_name(vk)
                if modifiers:
                    gesture_type = "hotkey"
                    keys = modifiers + ([key] if key else [])
                    action = {"type": "hotkey", "keys": keys}
                else:
                    gesture_type = "key"
                    action = {"type": "key", "key": key}
                items = [item]
                for following in range(index + 1, min(index + 5, len(observations))):
                    candidate = observations[following]
                    if candidate.get("kind") == "key_up" and event_for(candidate).get("vk") == vk:
                        consumed.add(following)
                        items.append(candidate)
                        break
                append({"type": gesture_type, "action": action}, items)
            index += 1
            continue

        index += 1

    for gesture in gestures:
        gesture.pop("_last_ts", None)
    return gestures
