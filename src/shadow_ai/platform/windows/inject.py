"""Low-level Win32 SendInput backend for Live keyboard and mouse actions.

The module imports cleanly on any platform and does not load ``ctypes`` until
the first real backend call.  It never uses the clipboard and never executes
generated code.  All methods are bounded, synchronous calls to ``SendInput``;
the caller (``WindowsExecutor``) owns action validation, coordinate mapping,
confirmation and serialization.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager

__all__ = ["WHEEL_DELTA", "InputInjectionError", "SendInputBackend", "utf16_code_units"]

WHEEL_DELTA = 120

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
_DPI_CONTEXT_PER_MONITOR_AWARE_V2 = -4

_MODIFIERS = {
    "ctrl": 0xA2,   # VK_LCONTROL
    "alt": 0xA4,    # VK_LMENU
    "shift": 0xA0,  # VK_LSHIFT
}

_NAMED_KEYS = {
    "enter": (0x0D, False),
    "escape": (0x1B, False),
    "tab": (0x09, False),
    "backspace": (0x08, False),
    "delete": (0x2E, True),
    "space": (0x20, False),
    "up": (0x26, True),
    "down": (0x28, True),
    "left": (0x25, True),
    "right": (0x27, True),
    "home": (0x24, True),
    "end": (0x23, True),
    "pageup": (0x21, True),
    "pagedown": (0x22, True),
    "insert": (0x2D, True),
    **{f"f{number}": (0x6F + number, False) for number in range(1, 13)},
}


class InputInjectionError(RuntimeError):
    """A Win32 input call could not be completed."""


def utf16_code_units(text: str) -> tuple[int, ...]:
    """Return the UTF-16LE code units sent with KEYEVENTF_UNICODE.

    Astral characters become a high/low surrogate pair.  ``surrogatepass``
    keeps already-present lone surrogates representable rather than silently
    replacing or dropping them.
    """

    raw = text.encode("utf-16-le", errors="surrogatepass")
    return tuple(
        int.from_bytes(raw[offset : offset + 2], "little")
        for offset in range(0, len(raw), 2)
    )


def _resolve_key(key: str) -> tuple[int, bool]:
    if key in _MODIFIERS:
        return _MODIFIERS[key], False
    if key in _NAMED_KEYS:
        return _NAMED_KEYS[key]
    if len(key) == 1 and key.isascii():
        if "a" <= key <= "z":
            return ord(key.upper()), False
        if "0" <= key <= "9":
            return ord(key), False
    raise InputInjectionError(f"unsupported Windows key token: {key!r}")


def _load_api():
    """Load and cache ctypes SendInput declarations on first real use."""

    import ctypes
    import sys
    from ctypes import wintypes

    if sys.platform != "win32":
        raise InputInjectionError("SendInput is available only on Windows")

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class INPUTUNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", INPUTUNION)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    send_input = user32.SendInput
    send_input.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    send_input.restype = wintypes.UINT
    get_metrics = user32.GetSystemMetrics
    get_metrics.argtypes = [ctypes.c_int]
    get_metrics.restype = ctypes.c_int

    set_thread_dpi = getattr(user32, "SetThreadDpiAwarenessContext", None)
    if set_thread_dpi is not None:
        set_thread_dpi.argtypes = [ctypes.c_void_p]
        set_thread_dpi.restype = ctypes.c_void_p

    return {
        "ctypes": ctypes,
        "INPUT": INPUT,
        "MOUSEINPUT": MOUSEINPUT,
        "KEYBDINPUT": KEYBDINPUT,
        "send_input": send_input,
        "get_metrics": get_metrics,
        "set_thread_dpi": set_thread_dpi,
    }


class SendInputBackend:
    """Concrete input backend implementing ``WindowsInputBackend``.

    Construction is side-effect free.  Win32/ctypes declarations are loaded
    on the first method call; no test in this repository calls that path on a
    real desktop.  Individual backend calls serialize on one re-entrant lock;
    ``WindowsExecutor`` additionally serializes each complete chord/action.
    """

    def __init__(self) -> None:
        self._api = None
        self._lock = threading.RLock()

    def _get_api(self):
        if self._api is None:
            self._api = _load_api()
        return self._api

    def _send(self, api, events) -> None:
        ctypes = api["ctypes"]
        event_array = (api["INPUT"] * len(events))(*events)
        inserted = api["send_input"](
            len(events), event_array, ctypes.sizeof(api["INPUT"])
        )
        if inserted != len(events):
            error = ctypes.get_last_error()
            raise InputInjectionError(
                f"SendInput inserted {inserted} of {len(events)} events "
                f"(Windows error {error})"
            )

    @staticmethod
    def _mouse(api, flags: int, dx: int = 0, dy: int = 0, data: int = 0):
        event = api["INPUT"]()
        event.type = INPUT_MOUSE
        event.u.mi = api["MOUSEINPUT"](dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
        return event

    @staticmethod
    def _keyboard(api, vk: int, scan: int, flags: int):
        event = api["INPUT"]()
        event.type = INPUT_KEYBOARD
        event.u.ki = api["KEYBDINPUT"](vk, scan, flags, 0, 0)
        return event

    @contextmanager
    def _dpi_aware_thread(self, api):
        setter = api["set_thread_dpi"]
        if setter is None:
            yield
            return
        ctypes = api["ctypes"]
        previous = setter(ctypes.c_void_p(_DPI_CONTEXT_PER_MONITOR_AWARE_V2))
        if not previous:
            raise InputInjectionError(
                "cannot enable per-monitor DPI awareness for SendInput"
            )
        try:
            yield
        finally:
            setter(previous)

    def _absolute(self, api, x: int, y: int) -> tuple[int, int]:
        with self._dpi_aware_thread(api):
            metrics = api["get_metrics"]
            left = metrics(76)    # SM_XVIRTUALSCREEN
            top = metrics(77)     # SM_YVIRTUALSCREEN
            width = metrics(78)   # SM_CXVIRTUALSCREEN
            height = metrics(79)  # SM_CYVIRTUALSCREEN
        if width <= 1 or height <= 1:
            raise InputInjectionError("virtual desktop geometry is unavailable")
        if not (left <= x < left + width and top <= y < top + height):
            raise InputInjectionError("target point is outside the virtual desktop")
        normalized_x = ((x - left) * 65535 + (width - 1) // 2) // (width - 1)
        normalized_y = ((y - top) * 65535 + (height - 1) // 2) // (height - 1)
        return max(0, min(65535, normalized_x)), max(0, min(65535, normalized_y))

    def move_to(self, x: int, y: int) -> None:
        with self._lock:
            api = self._get_api()
            nx, ny = self._absolute(api, x, y)
            flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
            self._send(api, [self._mouse(api, flags, nx, ny)])

    def click(self, button: str) -> None:
        if button == "left":
            down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        elif button == "right":
            down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        else:
            raise InputInjectionError(f"unsupported mouse button: {button!r}")
        with self._lock:
            api = self._get_api()
            self._send(api, [self._mouse(api, down)])
            try:
                self._send(api, [self._mouse(api, up)])
            except Exception:
                # One best-effort release.  SendInput is synchronous; a
                # second failure means the OS/desktop rejected input.
                try:
                    self._send(api, [self._mouse(api, up)])
                except Exception:
                    pass
                raise

    def scroll(self, delta: int) -> None:
        if isinstance(delta, bool) or not isinstance(delta, int) or delta == 0:
            raise InputInjectionError("wheel delta must be a non-zero integer")
        with self._lock:
            api = self._get_api()
            self._send(api, [self._mouse(api, MOUSEEVENTF_WHEEL, data=delta)])

    def type_text(self, text: str) -> None:
        units = utf16_code_units(text)
        with self._lock:
            api = self._get_api()
            for unit in units:
                down = self._keyboard(api, 0, unit, KEYEVENTF_UNICODE)
                up = self._keyboard(
                    api, 0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
                )
                self._send(api, [down])
                try:
                    self._send(api, [up])
                except Exception:
                    try:
                        self._send(api, [up])
                    except Exception:
                        pass
                    raise

    def _key_event(self, api, key: str, key_up: bool):
        vk, extended = _resolve_key(key)
        flags = KEYEVENTF_KEYUP if key_up else 0
        if extended:
            flags |= KEYEVENTF_EXTENDEDKEY
        return self._keyboard(api, vk, 0, flags)

    def key_down(self, key: str) -> None:
        with self._lock:
            api = self._get_api()
            self._send(api, [self._key_event(api, key, False)])

    def key_up(self, key: str) -> None:
        with self._lock:
            api = self._get_api()
            self._send(api, [self._key_event(api, key, True)])

    def press_key(self, key: str) -> None:
        with self._lock:
            api = self._get_api()
            self._send(api, [self._key_event(api, key, False)])
            try:
                self._send(api, [self._key_event(api, key, True)])
            except Exception:
                try:
                    self._send(api, [self._key_event(api, key, True)])
                except Exception:
                    pass
                raise

    def release_modifiers(self) -> None:
        """Best-effort release of left ctrl/alt/shift after a failed chord."""

        first_error: Exception | None = None
        with self._lock:
            api = self._get_api()
            for key in ("alt", "shift", "ctrl"):
                try:
                    self._send(api, [self._key_event(api, key, True)])
                except Exception as error:  # release all three, then report
                    if first_error is None:
                        first_error = error
        if first_error is not None:
            raise first_error
