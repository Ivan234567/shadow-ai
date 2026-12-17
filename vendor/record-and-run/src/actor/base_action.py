# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""
Standalone action framework for AgentR2.

Provides structured action classes for UI automation with grounding support.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple, Type
import ast
import itertools


# ============================================================================
# Argument Class
# ============================================================================

class Argument:
    """Wrapper for action arguments with description and optional freezing"""

    value: Any
    description: str = ""
    _frozen: bool = False

    def __init__(
        self,
        value: Any,
        description: str = "",
        frozen: bool = False
    ):
        if isinstance(value, Argument):
            inner = value
            self.value = inner.value
            self.description = description or inner.description
            self._frozen = frozen or inner._frozen
        else:
            self.value = value
            self.description = description
            self._frozen = frozen

    def __setattr__(self, name, value):
        # Block changing .value if frozen
        if hasattr(self, "_frozen"):
            if name == "value" and getattr(self, "_frozen", False):
                raise AttributeError(f"This {name} Argument.value is frozen and cannot be modified to {value}.")
        super().__setattr__(name, value)

    def __repr__(self):
        return f"{self.value}"

    def __getattr__(self, name):
        return getattr(self.value, name)

    def __str__(self):
        return str(self.value)

    def __eq__(self, other):
        if isinstance(other, Argument):
            return self.value == other.value
        return self.value == other


# ============================================================================
# Base Action Framework
# ============================================================================

_OP_REGISTRY: Dict[str, Type["BaseAction"]] = {}


def register(action_type: str):
    """Decorator to register action classes"""
    def deco(cls):
        _OP_REGISTRY[action_type] = cls
        return cls
    return deco


COMMON_EXECUTABLE_ACTIONS = {
    "SingleClickAction",
    "DoubleClickAction",
    "RightClickAction",
    "MoveAction",
    "DragAction",
    "TripleClickAction",
    "ScrollAction",
    "TypeAction",
    "PressKeyAction",
    "HotKeyAction",
    "CopyAction",
    "PasteAction",
    "SwitchWindowAction",
    "WaitAction",
    "FinishAction",
}


class BaseAction(ABC):
    """Base class for all UI actions"""

    type: str = "base"

    def __init__(self, **kwargs: Any):
        # Per-subclass counter for readable IDs
        cls = self.__class__
        if not hasattr(cls, "_counter"):
            cls._counter = itertools.count(1)
        n = next(cls._counter)
        self.id: str = f"{self.type}_{n}"

        for k, v in kwargs.items():
            # If an instance attribute already exists and is Argument → update it
            inst_arg = self.__dict__.get(k, None)
            if isinstance(inst_arg, Argument):
                inst_arg.value = v
                continue

            # If there is a class-level default Argument → clone it into the instance
            class_attr = getattr(self.__class__, k, None)
            if isinstance(class_attr, Argument):
                cloned = Argument(
                    value=v,
                    description=getattr(class_attr, "description", None),
                )
                setattr(self, k, cloned)
                continue

            # Otherwise, just set the attribute directly
            if k not in {"type", "id", "name"}:
                setattr(self, k, Argument(value=v))
            else:
                setattr(self, k, v)

        if not hasattr(self, "name"):
            self.name = self.id

    @property
    def arguments(self) -> Dict[str, Any]:
        """Return only the attributes that were provided through **kwargs"""
        reserved = {"type", "id", "name"}
        return {k: v for k, v in vars(self).items()
                if isinstance(v, Argument) and not k.startswith("_") and k not in reserved}

    @arguments.setter
    def arguments(self, value: Dict[str, Any]):
        for k, v in value.items():
            setattr(self, k, v)

    def get_gui_code(self) -> str:
        """Return an executable GUI code snippet (Python) reflecting this action"""
        pass

    @staticmethod
    def from_action(action_type: str, **kwargs: Any) -> "BaseAction":
        """Factory method to create action from type string"""
        cls = _OP_REGISTRY.get(action_type)
        if cls is None:
            raise ValueError(f"Unknown action type: {action_type}")
        return cls(**kwargs)

    def process_listlike_str(self, value):
        """Parse string representations of lists"""
        if isinstance(value, str):
            value = value.strip()
            if "[" in value and "]" in value:
                content = value.strip("[]")
                if content:
                    try:
                        parsed = ast.literal_eval(value)
                        if isinstance(parsed, list):
                            return parsed
                        else:
                            return [parsed] if parsed else []
                    except:
                        return [key.strip() for key in content.split(",") if key.strip()]
                else:
                    return []
            elif "+" in value:
                return [key.strip() for key in value.split("+")]
            else:
                return [value] if value else []
        elif isinstance(value, list):
            return value
        return value

    def __repr__(self):
        return f"{self.__class__.__name__}(id={self.id}, type={self.type}, arguments={self.arguments})"


# ============================================================================
# Click Actions
# ============================================================================

@register("SingleClickAction")
class SingleClickAction(BaseAction):
    type: str = "click"
    coordinate: Argument = Argument(
        value=None,
        description="The (x, y) coordinate to click on the screen."
    )
    button: Argument = Argument(
        value="left",
        description="The mouse button to click (left, right, middle)."
    )
    modifiers: Argument = Argument(
        value=None,
        description="Any keyboard modifiers to hold while clicking."
    )
    thought: Argument = Argument(
        value="",
        description="Description for grounding model."
    )

    def __init__(self, thought: str = "", coordinate: Tuple[float, float] = None,
                 button: str = "left", modifiers: str = None, **kwargs):
        super().__init__(thought=thought, coordinate=coordinate, button=button,
                        modifiers=modifiers, **kwargs)

    def get_gui_code(self) -> str:
        x, y = self.coordinate.value if self.coordinate.value else (None, None)
        btn = self.button.value
        mods = self.process_listlike_str(self.modifiers.value)
        code = "import pyautogui\n"
        if mods:
            code += f"for m in {repr(mods)}: pyautogui.keyDown(m)\n"
        code += f"pyautogui.click({repr(x)}, {repr(y)}, button={repr(btn)})\n"
        if mods:
            code += f"for m in {repr(list(reversed(mods)))}: pyautogui.keyUp(m)\n"
        return code

    @property
    def require_grounding(self) -> bool:
        return self.coordinate.value is None


@register("DoubleClickAction")
class DoubleClickAction(BaseAction):
    type: str = "double_click"
    coordinate: Argument = Argument(
        value=None,
        description="The (x, y) coordinate to double-click on the screen."
    )
    button: Argument = Argument(
        value="left",
        description="The mouse button to double-click (left, right, middle)."
    )
    thought: Argument = Argument(
        value="",
        description="Description for grounding model."
    )

    def __init__(self, thought: str = "", coordinate: Tuple[float, float] = None,
                 button: str = "left", **kwargs):
        super().__init__(thought=thought, coordinate=coordinate, button=button, **kwargs)

    def get_gui_code(self) -> str:
        x, y = self.coordinate.value if self.coordinate.value else (None, None)
        btn = self.button.value
        return (
            "import pyautogui\n"
            f"pyautogui.doubleClick({repr(x)}, {repr(y)}, button={repr(btn)})\n"
        )

    @property
    def require_grounding(self) -> bool:
        return self.coordinate.value is None


@register("TripleClickAction")
class TripleClickAction(BaseAction):
    type: str = "triple_click"
    coordinate: Argument = Argument(
        value=None,
        description="The (x, y) coordinate to triple-click on the screen."
    )
    button: Argument = Argument(
        value="left",
        description="The mouse button to triple-click (left, right, middle)."
    )
    thought: Argument = Argument(
        value="",
        description="Description for grounding model."
    )

    def __init__(self, thought: str = "", coordinate: Tuple[float, float] = None,
                 button: str = "left", **kwargs):
        super().__init__(thought=thought, coordinate=coordinate, button=button, **kwargs)

    def get_gui_code(self) -> str:
        x, y = self.coordinate.value if self.coordinate.value else (None, None)
        btn = self.button.value
        return (
            "import pyautogui\n"
            f"pyautogui.tripleClick({repr(x)}, {repr(y)}, button={repr(btn)})\n"
        )

    @property
    def require_grounding(self) -> bool:
        return self.coordinate.value is None


@register("RightClickAction")
class RightClickAction(BaseAction):
    type: str = "right_click"
    coordinate: Argument = Argument(
        value=None,
        description="The (x, y) coordinate to right-click on the screen."
    )
    thought: Argument = Argument(
        value="",
        description="Description for grounding model."
    )

    def __init__(self, thought: str = "", coordinate: Tuple[float, float] = None, **kwargs):
        super().__init__(thought=thought, coordinate=coordinate, **kwargs)

    def get_gui_code(self) -> str:
        x, y = self.coordinate.value if self.coordinate.value else (None, None)
        return (
            "import pyautogui\n"
            f"pyautogui.click({repr(x)}, {repr(y)}, button='right')\n"
        )

    @property
    def require_grounding(self) -> bool:
        return self.coordinate.value is None


# ============================================================================
# Mouse Movement Actions
# ============================================================================

@register("MoveAction")
class MoveAction(BaseAction):
    type: str = "move_abs"
    coordinate: Argument = Argument(
        value=None,
        description="The (x, y) coordinate to move the mouse."
    )
    duration: Argument = Argument(
        value=0.0,
        description="Seconds to move the mouse."
    )
    thought: Argument = Argument(
        value="",
        description="Description for grounding model."
    )

    def __init__(self, thought: str = "", coordinate: Tuple[float, float] = None,
                 duration: float = 0.0, **kwargs):
        super().__init__(thought=thought, coordinate=coordinate, duration=duration, **kwargs)

    def get_gui_code(self) -> str:
        x, y = self.coordinate.value if self.coordinate.value else (None, None)
        d = self.duration.value
        return (
            "import pyautogui\n"
            f"pyautogui.moveTo({repr(x)}, {repr(y)}, duration={d})\n"
        )

    @property
    def require_grounding(self) -> bool:
        return self.coordinate.value is None


@register("DragAction")
class DragAction(BaseAction):
    type: str = "drag"
    start_coordinate: Argument = Argument(
        value=None,
        description="The (x, y) coordinate to start dragging from."
    )
    end_coordinate: Argument = Argument(
        value=None,
        description="The (x, y) coordinate to drag to."
    )
    duration: Argument = Argument(
        value=2.0,
        description="Seconds to drag the mouse."
    )
    thought: Argument = Argument(
        value="",
        description="General description."
    )
    thought_for_start_coordinate: Argument = Argument(
        value="",
        description="The thought or description for the start coordinate."
    )
    thought_for_end_coordinate: Argument = Argument(
        value="",
        description="The thought or description for the end coordinate."
    )

    def __init__(self, thought: str = "", start_coordinate: Tuple[float, float] = None,
                 end_coordinate: Tuple[float, float] = None, duration: float = 2.0,
                 thought_for_start_coordinate: str = "", thought_for_end_coordinate: str = "",
                 **kwargs):
        super().__init__(thought=thought, start_coordinate=start_coordinate,
                        end_coordinate=end_coordinate, duration=duration,
                        thought_for_start_coordinate=thought_for_start_coordinate,
                        thought_for_end_coordinate=thought_for_end_coordinate, **kwargs)

    def get_gui_code(self) -> str:
        x1, y1 = self.start_coordinate.value if self.start_coordinate.value else (None, None)
        x2, y2 = self.end_coordinate.value if self.end_coordinate.value else (None, None)
        d = self.duration.value
        return (
            "import pyautogui\n"
            f"pyautogui.moveTo({x1}, {y1})\n"
            f"pyautogui.mouseDown()\n"
            f"pyautogui.dragTo({x2}, {y2}, duration={d}, button='left')\n"
            f"pyautogui.mouseUp()\n"
        )

    @property
    def require_grounding(self) -> bool:
        return self.start_coordinate.value is None or self.end_coordinate.value is None


# ============================================================================
# Scroll Action
# ============================================================================

@register("ScrollAction")
class ScrollAction(BaseAction):
    type: str = "scroll"
    dx: Argument = Argument(
        value=0,
        description="Horizontal scroll amount."
    )
    dy: Argument = Argument(
        value=0,
        description="Vertical scroll amount."
    )
    direction: Argument = Argument(
        value="up",
        description="Scroll direction (up, down, left, right)."
    )
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", dx: int = 0, dy: int = 0,
                 direction: str = "up", **kwargs):
        super().__init__(thought=thought, dx=dx, dy=dy, direction=direction, **kwargs)

    def get_gui_code(self) -> str:
        if isinstance(self.dx.value, str):
            self.dx.value = int(self.dx.value)
        if isinstance(self.dy.value, str):
            self.dy.value = int(self.dy.value)
        dx = abs(self.dx.value)
        dy = abs(self.dy.value)
        direction = self.direction.value

        if "up" in direction:
            return f"import pyautogui\npyautogui.scroll({dy})\n"
        elif "down" in direction:
            return f"import pyautogui\npyautogui.scroll(-{dy})\n"
        elif "left" in direction:
            return f"import pyautogui\npyautogui.hscroll(-{dx})\n"
        elif "right" in direction:
            return f"import pyautogui\npyautogui.hscroll({dx})\n"


# ============================================================================
# Keyboard Actions
# ============================================================================

@register("TypeAction")
class TypeAction(BaseAction):
    type: str = "type"
    input_mode: Argument = Argument(
        value="keyboard",
        description="Input mode (keyboard or copy_paste)."
    )
    text: Argument = Argument(
        value="",
        description="Text to type."
    )
    end_with_enter: Argument = Argument(
        value=True,
        description="Whether to end with Enter key."
    )
    line_by_line: Argument = Argument(
        value=True,
        description="Whether to type each line separately (adds Enter between lines)."
    )
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", input_mode: str = "keyboard", text: str = "",
                 end_with_enter: bool = True, line_by_line: bool = True, **kwargs):
        super().__init__(thought=thought, input_mode=input_mode, text=text,
                        end_with_enter=end_with_enter, line_by_line=line_by_line, **kwargs)

    def get_gui_code(self) -> str:
        text = self.text.value

        # Fast path: type or paste the full text without adding per-line Enters
        if not self.line_by_line.value:
            code = "import pyautogui\nimport pyperclip\n"
            code += f"pyperclip.copy({repr(text)})\n"
            code += "pyautogui.hotkey('ctrl', 'v')\n"
            if self.end_with_enter.value:
                code += "pyautogui.press('enter')\n"
            return code

        lines = text.split("\n")
        code = "import pyautogui\n"
        for i, line in enumerate(lines):
            line = line.strip()
            if self.input_mode.value == "keyboard":
                code += f"pyautogui.write({repr(line)}, interval=0.05)\n"
            elif self.input_mode.value == "copy_paste":
                code += "import pyperclip\n"
                code += f"pyperclip.copy({repr(line)})\n"
                code += "pyautogui.hotkey('ctrl', 'v')\n"
            if i < len(lines) - 1 and self.end_with_enter.value:
                code += "pyautogui.press('enter')\n"

        return code


@register("PressKeyAction")
class PressKeyAction(BaseAction):
    type: str = "press_key"
    key: Argument = Argument(
        value=None,
        description="The key to press."
    )
    presses: Argument = Argument(
        value=1,
        description="Number of times to press the key."
    )
    interval: Argument = Argument(
        value=0.0,
        description="Seconds between key presses."
    )
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", key: str = "", presses: int = 1,
                 interval: float = 0.0, **kwargs):
        super().__init__(thought=thought, key=key, presses=presses, interval=interval, **kwargs)

    def get_gui_code(self) -> str:
        key = self.key.value.lower().replace('_', '') if isinstance(self.key.value, str) else self.key.value
        presses = self.presses.value if self.presses.value else 1
        interval = self.interval.value if self.interval.value else 0.0
        return (
            "import pyautogui\n"
            f"pyautogui.press({repr(key)}, presses={presses}, interval={interval})\n"
        )


@register("HotKeyAction")
class HotKeyAction(BaseAction):
    type: str = "hot_key"
    keys: Argument = Argument(
        value=None,
        description="The keys to press together. Must be a list of strings."
    )
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", keys: Optional[List[str]] = None, **kwargs):
        super().__init__(thought=thought, keys=keys, **kwargs)

    def get_gui_code(self) -> str:
        # [shadow-ai patch] через WinAPI: pyautogui.hotkey("win", "r") открывал Пуск
        key_content = [k.lower().replace('_', '') for k in self.process_listlike_str(self.keys.value)]
        return (
            "from src.actor.keyinput import hotkey\n"
            f"hotkey({key_content!r})\n"
        )


# ============================================================================
# Utility Actions
# ============================================================================

@register("ScreenshotAction")
class ScreenshotAction(BaseAction):
    type: str = "screenshot"
    path: Argument = Argument(
        value="screenshot.png",
        description="Path to save screenshot."
    )
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", path: str = "screenshot.png", **kwargs):
        super().__init__(thought=thought, path=path, **kwargs)

    def get_gui_code(self) -> str:
        path = self.path.value
        return (
            "import pyautogui\n"
            f"pyautogui.screenshot({repr(path)})\n"
        )


@register("CopyAction")
class CopyAction(BaseAction):
    type: str = "copy"
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", **kwargs):
        super().__init__(thought=thought, **kwargs)

    def get_gui_code(self) -> str:
        return "import pyautogui\npyautogui.hotkey('ctrl', 'c')\n"


@register("PasteAction")
class PasteAction(BaseAction):
    type: str = "paste"
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", **kwargs):
        super().__init__(thought=thought, **kwargs)

    def get_gui_code(self) -> str:
        return "import pyautogui\npyautogui.hotkey('ctrl', 'v')\n"


@register("SwitchWindowAction")
class SwitchWindowAction(BaseAction):
    type: str = "switch_window"
    direction: Argument = Argument(
        value="next",
        description="Direction to switch window (next or prev)."
    )
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", direction: str = "next", **kwargs):
        super().__init__(thought=thought, direction=direction, **kwargs)

    def get_gui_code(self) -> str:
        direction = self.direction.value
        if direction == "prev":
            return "import pyautogui\npyautogui.hotkey('alt', 'shift', 'tab')\n"
        return "import pyautogui\npyautogui.hotkey('alt', 'tab')\n"


@register("WaitAction")
class WaitAction(BaseAction):
    type: str = "wait"
    duration: Argument = Argument(
        value=0.5,
        description="Seconds to wait."
    )
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", duration: float = 0.5, **kwargs):
        super().__init__(thought=thought, duration=duration, **kwargs)

    def get_gui_code(self) -> str:
        return f"import time\ntime.sleep({self.duration.value})\n"


@register("FinishAction")
class FinishAction(BaseAction):
    type: str = "finish"
    thought: Argument = Argument(
        value="",
        description="Description."
    )

    def __init__(self, thought: str = "", **kwargs):
        super().__init__(thought=thought, **kwargs)

    def get_gui_code(self) -> str:
        # Return empty script (valid Python) to signal task completion
        return "#Task completed"
