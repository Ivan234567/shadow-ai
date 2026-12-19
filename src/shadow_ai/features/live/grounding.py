"""Optional Windows UI Automation refinement for Live click actions."""

from __future__ import annotations

import math
import re
import threading
import time
from collections import deque
from typing import Any

from .actions import ClickAction, to_pixels

_STOP_WORDS = frozenset((
    "кнопка", "кнопку", "кнопки", "ссылка", "ссылку", "ссылки", "поле",
    "поля", "элемент", "элемента", "значок", "иконка", "вкладка", "вкладку",
    "меню", "пункт", "на", "в", "во", "с", "со", "для", "по", "и", "или",
    "button", "link", "field", "icon", "tab", "menu", "item", "the", "and",
    "open", "click", "нажми", "нажать", "открой", "открыть",
))
_INTERACTIVE_TYPES = frozenset((
    "ButtonControl", "HyperlinkControl", "EditControl", "CheckBoxControl",
    "RadioButtonControl", "ComboBoxControl", "MenuItemControl", "TabItemControl",
    "ListItemControl", "SplitButtonControl", "TreeItemControl", "DataItemControl",
))
_SKIP_TYPES = frozenset((
    "WindowControl", "PaneControl", "DocumentControl", "GroupControl",
    "TitleBarControl", "ScrollBarControl", "ToolBarControl", "MenuBarControl",
    "StatusBarControl", "TextControl",
))


def _norm(value: Any) -> str:
    text = str(value or "").strip().lower().replace("ё", "е")
    text = re.sub(r"[«»\"'`]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _tokens(text: str) -> list[str]:
    return [
        token for token in re.split(r"[^\w-]+", text)
        if len(token) >= 3 and token not in _STOP_WORDS
    ]


def _score(target: str, name: str) -> float:
    if not target or not name:
        return 0.0
    if target == name:
        return 100.0
    if len(name) >= 3 and name in target:
        return 82.0 + min(10.0, len(name))
    if len(target) >= 3 and target in name:
        return 78.0
    wanted = _tokens(target)
    if not wanted:
        return 0.0
    hits = 0
    for token in wanted:
        if token in name or (len(name) >= 3 and name in token):
            hits += 1
    if not hits:
        return 0.0
    return 45.0 + 35.0 * hits / len(wanted)


def _rect_tuple(control: Any) -> tuple[int, int, int, int] | None:
    try:
        rect = control.BoundingRectangle
        left = int(rect.left)
        top = int(rect.top)
        right = int(rect.right)
        bottom = int(rect.bottom)
    except Exception:  # noqa: BLE001
        return None
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def _clickable_point(control: Any) -> tuple[int, int] | None:
    try:
        x, y, ok = control.GetClickablePoint()
        if ok and (int(x) != 0 or int(y) != 0):
            return int(x), int(y)
    except Exception:  # noqa: BLE001
        pass
    rect = _rect_tuple(control)
    if rect is None:
        return None
    left, top, right, bottom = rect
    return (left + right) // 2, (top + bottom) // 2


def _walk(root: Any, *, max_nodes: int, deadline: float):
    queue = deque([(root, 0)])
    seen = 0
    while queue and seen < max_nodes and time.monotonic() < deadline:
        control, depth = queue.popleft()
        seen += 1
        yield control
        if depth >= 24:
            continue
        try:
            children = control.GetChildren()
        except Exception:  # noqa: BLE001
            continue
        for child in children:
            queue.append((child, depth + 1))


def _window_root(control: Any):
    current = control
    root = control
    for _ in range(12):
        if current is None:
            break
        root = current
        try:
            if current.ControlTypeName == "WindowControl":
                return current
            current = current.GetParentControl()
        except Exception:  # noqa: BLE001
            break
    return root


def _norm_point(px: int, py: int, monitor: dict[str, Any]) -> tuple[float, float]:
    left = int(monitor.get("left", monitor.get("x", 0)))
    top = int(monitor.get("top", monitor.get("y", 0)))
    width = max(1, int(monitor.get("width", 1)) - 1)
    height = max(1, int(monitor.get("height", 1)) - 1)
    x = min(1000.0, max(0.0, (int(px) - left) * 1000.0 / width))
    y = min(1000.0, max(0.0, (int(py) - top) * 1000.0 / height))
    return round(x, 2), round(y, 2)


class UiaGrounder:
    """Refine a click using the Windows accessibility tree when it is available.

    The model still supplies a best-effort coordinate and an optional semantic
    target.  This grounder only replaces the point when it finds a confident
    named control in the window under that point.  A missing library, a closed
    accessibility tree, COM errors or a timeout all fall back to the model's
    original action without breaking the Live turn.
    """

    def __init__(self, *, timeout: float = 2.5, max_nodes: int = 2500) -> None:
        self.timeout = max(0.1, float(timeout))
        self.max_nodes = max(50, int(max_nodes))
        self._local = threading.local()

    def _auto(self):
        import uiautomation as auto
        if not getattr(self._local, "ready", False):
            auto.InitializeUIAutomationInCurrentThread()
            self._local.ready = True
        return auto

    def __call__(self, action: ClickAction, observation: Any) -> ClickAction | None:
        if not isinstance(action, ClickAction):
            return None
        try:
            auto = self._auto()
            monitor = observation.monitor
            pixel = to_pixels(action, monitor)
            if pixel is None:
                return None
            px, py = pixel
            point_control = auto.ControlFromPoint(int(px), int(py))
        except Exception:  # noqa: BLE001
            return None

        target = _norm(action.target)
        if not target:
            if point_control is None:
                return None
            try:
                if point_control.ControlTypeName in _SKIP_TYPES:
                    return None
            except Exception:  # noqa: BLE001
                return None
            rect = _rect_tuple(point_control)
            if rect is None:
                return None
            left, top, right, bottom = rect
            width, height = right - left, bottom - top
            monitor_width = max(1, int(monitor.get("width", 1)))
            monitor_height = max(1, int(monitor.get("height", 1)))
            # With no semantic target, only snap to a modest control under the
            # model's own point.  Large containers are deliberately ignored.
            if width > 0.9 * monitor_width or height > 0.75 * monitor_height:
                return None
            if width * height > 0.45 * monitor_width * monitor_height:
                return None
            if math.hypot((left + right) / 2.0 - px, (top + bottom) / 2.0 - py) > 140:
                return None
            surface = point_control
        else:
            if point_control is None:
                return None
            # Only inspect the window the model actually tried to click.  A
            # global/foreground search can find the same phrase in another
            # window (for example, in the chat transcript) and teleport the
            # click to a completely unrelated control.
            root = _window_root(point_control)
            if root is None:
                return None
            monitor_width = max(1, int(monitor.get("width", 1)))
            monitor_height = max(1, int(monitor.get("height", 1)))
            # UI Automation may refine a point, but it must not move it to a
            # different part of the window.  A point inside a control has
            # distance zero; outside it we allow only a small correction.
            max_distance = max(36.0, min(140.0, max(monitor_width, monitor_height) * 0.085))
            deadline = time.monotonic() + self.timeout
            best: tuple[float, float, Any] | None = None
            for control in _walk(root, max_nodes=self.max_nodes, deadline=deadline):
                try:
                    kind = control.ControlTypeName
                    name = _norm(control.Name)
                    if getattr(control, "IsOffscreen", False):
                        continue
                except Exception:  # noqa: BLE001
                    continue
                if not name or kind in _SKIP_TYPES:
                    continue
                score = _score(target, name)
                if score < 55.0:
                    continue
                if kind in _INTERACTIVE_TYPES:
                    score += 7.0
                rect = _rect_tuple(control)
                if rect is None:
                    continue
                dx = max(rect[0] - px, 0, px - rect[2])
                dy = max(rect[1] - py, 0, py - rect[3])
                edge_distance = math.hypot(dx, dy)
                if edge_distance > max_distance:
                    continue
                score -= min(12.0, edge_distance / 20.0)
                if best is None or (score, -edge_distance) > (best[0], best[1]):
                    best = (score, -edge_distance, control)
            if best is None or best[2] is None:
                return None
            surface = best[2]

        point = _clickable_point(surface)
        if point is None:
            return None
        nx, ny = _norm_point(point[0], point[1], monitor)
        if nx == action.x and ny == action.y:
            return None
        try:
            return ClickAction(x=nx, y=ny, button=action.button, target=action.target)
        except Exception:  # noqa: BLE001
            return None
