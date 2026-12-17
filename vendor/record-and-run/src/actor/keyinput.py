# Copyright (c) Shadow AI project.
#
# [shadow-ai patch] Синтез клавиатуры через WinAPI.
# pyautogui.hotkey('win', 'r') на практике открывал «Пуск» вместо окна «Выполнить»:
# клавиша Win успевала обработаться отдельно. Здесь комбинация отправляется
# с явным порядком keydown/keyup и паузами, что даёт стабильный Win+R и т.п.

import ctypes
import time

_u = ctypes.windll.user32

VK = {
    "win": 0x5B, "winleft": 0x5B, "winright": 0x5C, "cmd": 0x5B,
    "ctrl": 0x11, "control": 0x11, "ctrlleft": 0xA2, "ctrlright": 0xA3,
    "alt": 0x12, "altleft": 0xA4, "altright": 0xA5,
    "shift": 0x10, "shiftleft": 0xA0, "shiftright": 0xA1,
    "esc": 0x1B, "escape": 0x1B,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "insert": 0x2D, "menu": 0x5D, "printscreen": 0x2C,
}
for _i in range(1, 13):
    VK[f"f{_i}"] = 0x6F + _i


def _vk(key: str) -> int:
    name = key.lower().replace("_", "").replace("-", "").strip()
    if name in VK:
        return VK[name]
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    raise ValueError(f"unknown key: {key}")


def _down(code: int) -> None:
    _u.keybd_event(code, 0, 0, 0)


def _up(code: int) -> None:
    _u.keybd_event(code, 0, 2, 0)


def hotkey(keys, pause: float = 0.04) -> None:
    """Нажать комбинацию: все клавиши вниз по порядку, затем вверх в обратном."""
    codes = [_vk(k) for k in keys if str(k).strip()]
    if not codes:
        return
    for code in codes:
        _down(code)
        time.sleep(pause)
    time.sleep(0.02)
    for code in reversed(codes):
        _up(code)
        time.sleep(pause)


def press(key: str, pause: float = 0.03) -> None:
    code = _vk(key)
    _down(code)
    time.sleep(pause)
    _up(code)
