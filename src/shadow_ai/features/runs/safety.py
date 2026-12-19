"""Local safety policy for actions proposed by the legacy AgentR2 executor."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_SUSPICIOUS_TEXT = re.compile(
    r"(?i)(?:^|[\s;|&])(?:powershell|pwsh|cmd(?:\.exe)?|reg(?:\.exe)?|format(?:\.com)?|"
    r"shutdown|taskkill|del|erase|rd|rmdir|rm|remove-item|invoke-expression|iex|curl|wget|"
    r"bitsadmin|certutil|net\s+user|net\s+localgroup|runas|schtasks|wmic|regedit|diskpart)\b"
)

_KNOWN_TYPES = {
    "click", "double_click", "triple_click", "right_click", "move_abs", "drag",
    "scroll", "type", "press_key", "hot_key", "screenshot", "copy", "paste",
    "switch_window", "wait", "finish",
}


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    requires_confirmation: bool
    reason: str = ""
    rule: str = ""


@dataclass(frozen=True, slots=True)
class ActionInfo:
    type: str
    args: dict[str, Any]
    summary: str


def _plain(value: Any) -> Any:
    if hasattr(value, "value"):
        value = value.value
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    return str(value)


def action_info(action: Any) -> ActionInfo:
    kind = str(getattr(action, "type", "") or "")
    args: dict[str, Any] = {}
    try:
        arguments = action.arguments
    except Exception:  # noqa: BLE001 — unknown third-party action
        arguments = {}
    if isinstance(arguments, dict):
        args = {str(key): _plain(value) for key, value in arguments.items()}
    thought = getattr(action, "thought", None)
    thought = _plain(thought) if thought is not None else ""
    if kind == "click":
        summary = f"клик {args.get('button', 'left')} в ({args.get('coordinate')})"
    elif kind == "type":
        text = str(args.get("text", ""))
        summary = f"ввод текста: {text[:160]}" + ("…" if len(text) > 160 else "")
    elif kind == "hot_key":
        summary = "комбинация " + "+".join(str(item) for item in (args.get("keys") or []))
    elif kind == "press_key":
        summary = f"клавиша {args.get('key')}"
    else:
        summary = kind or "действие"
    if thought:
        summary += f" — {str(thought)[:180]}"
    return ActionInfo(type=kind, args=args, summary=summary[:700])


def _keys_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.replace("_", "").replace(" ", "")
        value = value.strip("[]")
        return [part.strip().lower() for part in re.split(r"[+,]", value) if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).lower().replace("_", "").replace(" ", "") for item in value]
    return []


def assess_action(action: Any) -> PolicyDecision:
    info = action_info(action)
    kind = info.type
    args = info.args
    if kind not in _KNOWN_TYPES:
        return PolicyDecision(True, "Неизвестный тип действия — нужно подтверждение", "unknown_action")

    if kind == "hot_key":
        keys = _keys_list(args.get("keys"))
        joined = "+".join(keys)
        if "win" in keys or joined in {
            "alt+f4", "ctrl+alt+delete", "ctrl+alt+del",
            "ctrl+shift+escape", "ctrl+shift+esc",
        }:
            return PolicyDecision(
                True,
                f"Системная комбинация: {joined or 'неизвестно'}",
                "system_hotkey",
            )
    if kind == "press_key":
        key = str(args.get("key") or "").lower().replace("_", "")
        if key in {"delete", "del"}:
            return PolicyDecision(True, "Клавиша Delete может удалить данные", "delete_key")
    if kind == "type":
        text = str(args.get("text") or "")
        if _SUSPICIOUS_TEXT.search(text):
            return PolicyDecision(
                True,
                "Текст содержит команду, изменяющую систему или файлы",
                "suspicious_text",
            )
    return PolicyDecision(False)
