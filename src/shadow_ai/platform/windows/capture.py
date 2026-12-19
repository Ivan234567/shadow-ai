"""Windows display discovery and physical-pixel capture.

The shared geometry uses physical pixels. Windows virtualizes monitor bounds
for DPI-unaware processes, so every enumeration and capture switches only the
calling thread to per-monitor-v2 awareness and restores it afterwards. This
module never changes process-wide DPI awareness: the host process may own a
desktop window with different requirements.
"""

from __future__ import annotations

import base64
import ctypes
import io
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from ...core.geometry import Monitor, PixelPoint, Rect

_IS_WINDOWS = sys.platform == "win32"
_MONITORINFOF_PRIMARY = 0x1
_MDT_EFFECTIVE_DPI = 0
_DPI_CONTEXT_PER_MONITOR_AWARE_V2 = -4

if _IS_WINDOWS:
    from ctypes import wintypes

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class _MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    class _DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("DeviceName", wintypes.WCHAR * 32),
            ("DeviceString", wintypes.WCHAR * 128),
            ("StateFlags", wintypes.DWORD),
            ("DeviceID", wintypes.WCHAR * 128),
            ("DeviceKey", wintypes.WCHAR * 128),
        ]

    _MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HANDLE,
        wintypes.HDC,
        ctypes.POINTER(_RECT),
        wintypes.LPARAM,
    )


@dataclass(frozen=True, slots=True)
class DisplayInfo:
    """One physical display as reported by Windows."""

    id: str
    name: str
    bounds: Rect
    work_area: Rect
    dpi: int
    scale_factor: float
    primary: bool = False

    @property
    def monitor(self) -> Monitor:
        return Monitor(
            id=self.id,
            bounds=self.bounds,
            scale_factor=self.scale_factor,
            primary=self.primary,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "primary": self.primary,
            "x": self.bounds.x,
            "y": self.bounds.y,
            "width": self.bounds.width,
            "height": self.bounds.height,
            "work_x": self.work_area.x,
            "work_y": self.work_area.y,
            "work_width": self.work_area.width,
            "work_height": self.work_area.height,
            "dpi": self.dpi,
            "scale_factor": self.scale_factor,
        }


@dataclass(frozen=True, slots=True)
class CaptureResult:
    """PNG capture of one display and the cursor position at capture time."""

    display: DisplayInfo
    width: int
    height: int
    png: bytes
    cursor: PixelPoint | None = None

    def to_base64(self) -> str:
        return base64.b64encode(self.png).decode("ascii")


def select_display(
    displays: tuple[DisplayInfo, ...], display_id: str | None = None
) -> DisplayInfo:
    """Choose an explicit display, otherwise the primary, otherwise the first."""
    if not displays:
        raise LookupError("no displays found")
    if display_id:
        for display in displays:
            if display.id == display_id:
                return display
        raise LookupError(f"unknown display id: {display_id}")
    for display in displays:
        if display.primary:
            return display
    return displays[0]


def list_displays() -> tuple[DisplayInfo, ...]:
    """Return displays with physical bounds, work areas and effective DPI."""
    if not _IS_WINDOWS:
        raise RuntimeError("display capture is only supported on Windows")
    api = _winapi()
    with _dpi_awareness(api):
        return _list_displays(api)


def capture_display(display_id: str | None = None) -> CaptureResult:
    """Capture one display as PNG in physical pixels.

    The cursor is reported separately. ``mss`` captures pixels without drawing
    the cursor, so no synthetic marker is added to the screenshot.
    """
    if not _IS_WINDOWS:
        raise RuntimeError("display capture is only supported on Windows")
    api = _winapi()
    with _dpi_awareness(api):
        displays = _list_displays(api)
        display = select_display(displays, display_id)
        png = _grab(display)
        cursor = _cursor_position(api)
    return CaptureResult(
        display=display,
        width=display.bounds.width,
        height=display.bounds.height,
        png=png,
        cursor=cursor,
    )


# --------------------------------------------------------------------- Windows API
if _IS_WINDOWS:

    class _WinApi:
        def __init__(self) -> None:
            self.user32 = ctypes.WinDLL("user32", use_last_error=True)
            self.user32.EnumDisplayMonitors.argtypes = [
                wintypes.HDC,
                ctypes.POINTER(_RECT),
                _MONITORENUMPROC,
                wintypes.LPARAM,
            ]
            self.user32.EnumDisplayMonitors.restype = wintypes.BOOL
            self.user32.GetMonitorInfoW.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(_MONITORINFOEXW),
            ]
            self.user32.GetMonitorInfoW.restype = wintypes.BOOL
            self.user32.EnumDisplayDevicesW.argtypes = [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.POINTER(_DISPLAY_DEVICEW),
                wintypes.DWORD,
            ]
            self.user32.EnumDisplayDevicesW.restype = wintypes.BOOL
            self.user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            self.user32.GetCursorPos.restype = wintypes.BOOL

            self.set_thread_context = getattr(
                self.user32, "SetThreadDpiAwarenessContext", None
            )
            if self.set_thread_context is not None:
                self.set_thread_context.argtypes = [ctypes.c_void_p]
                self.set_thread_context.restype = ctypes.c_void_p

            self.get_dpi_for_monitor = None
            try:
                shcore = ctypes.WinDLL("shcore", use_last_error=True)
                function = shcore.GetDpiForMonitor
                function.argtypes = [
                    wintypes.HANDLE,
                    ctypes.c_int,
                    ctypes.POINTER(wintypes.UINT),
                    ctypes.POINTER(wintypes.UINT),
                ]
                function.restype = ctypes.c_long
                self.get_dpi_for_monitor = function
            except (AttributeError, OSError):
                pass


def _winapi() -> "_WinApi":
    if not _IS_WINDOWS:
        raise RuntimeError("display capture is only supported on Windows")
    global _WINAPI
    try:
        return _WINAPI
    except NameError:
        _WINAPI = _WinApi()
        return _WINAPI


@contextmanager
def _dpi_awareness(api: "_WinApi") -> Iterator[None]:
    setter = api.set_thread_context
    if setter is None:
        # Windows older than 10 1607 cannot switch per-thread DPI awareness.
        # The host may still be per-monitor aware; otherwise errors are visible
        # in the returned physical bounds and capture sizes.
        yield
        return

    previous = setter(ctypes.c_void_p(_DPI_CONTEXT_PER_MONITOR_AWARE_V2))
    if not previous:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        setter(previous)


def _list_displays(api: "_WinApi") -> tuple[DisplayInfo, ...]:
    handles: list[object] = []

    @_MONITORENUMPROC
    def collect(hmonitor, _hdc, _rect, _param):  # noqa: ANN001
        handles.append(hmonitor)
        return True

    if not api.user32.EnumDisplayMonitors(None, None, collect, 0):
        raise ctypes.WinError(ctypes.get_last_error())

    displays: list[DisplayInfo] = []
    for handle in handles:
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not api.user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())

        monitor_rect = info.rcMonitor
        work_rect = info.rcWork
        bounds = Rect(
            monitor_rect.left,
            monitor_rect.top,
            monitor_rect.right - monitor_rect.left,
            monitor_rect.bottom - monitor_rect.top,
        )
        if (
            work_rect.right > work_rect.left
            and work_rect.bottom > work_rect.top
        ):
            work_area = Rect(
                work_rect.left,
                work_rect.top,
                work_rect.right - work_rect.left,
                work_rect.bottom - work_rect.top,
            )
        else:
            work_area = bounds

        device = str(info.szDevice)
        dpi = _dpi_for(api, handle)
        displays.append(
            DisplayInfo(
                id=device,
                name=_friendly_name(api, device),
                bounds=bounds,
                work_area=work_area,
                dpi=dpi,
                scale_factor=dpi / 96.0,
                primary=bool(info.dwFlags & _MONITORINFOF_PRIMARY),
            )
        )

    if not displays:
        raise RuntimeError("Windows returned no displays")
    return tuple(displays)


def _dpi_for(api: "_WinApi", handle: object) -> int:
    function = api.get_dpi_for_monitor
    if function is None:
        return 96
    dx = wintypes.UINT()
    dy = wintypes.UINT()
    if function(handle, _MDT_EFFECTIVE_DPI, ctypes.byref(dx), ctypes.byref(dy)) != 0:
        return 96
    return int(dx.value) if dx.value > 0 else 96


def _friendly_name(api: "_WinApi", device: str) -> str:
    """Return the monitor's friendly name when Windows exposes it."""
    adapter = _DISPLAY_DEVICEW()
    adapter.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
    if not api.user32.EnumDisplayDevicesW(device, 0, ctypes.byref(adapter), 0):
        return device

    name = adapter.DeviceString
    monitor = _DISPLAY_DEVICEW()
    monitor.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
    if api.user32.EnumDisplayDevicesW(adapter.DeviceName, 0, ctypes.byref(monitor), 0):
        name = monitor.DeviceString or name
    return name or device


def _cursor_position(api: "_WinApi") -> PixelPoint | None:
    point = wintypes.POINT()
    if not api.user32.GetCursorPos(ctypes.byref(point)):
        return None
    return PixelPoint(int(point.x), int(point.y))


def _grab(display: DisplayInfo) -> bytes:
    try:
        import mss
        from PIL import Image
    except ImportError as error:
        raise RuntimeError("screen capture requires mss and Pillow") from error

    factory = getattr(mss, "MSS", None) or mss.mss
    monitor = {
        "left": display.bounds.x,
        "top": display.bounds.y,
        "width": display.bounds.width,
        "height": display.bounds.height,
    }
    with factory() as capture:
        shot = capture.grab(monitor)
        rgb = shot.rgb

    image = Image.frombytes("RGB", (display.bounds.width, display.bounds.height), rgb)
    if image.size != (display.bounds.width, display.bounds.height):
        raise RuntimeError(
            f"capture size {image.size} does not match display "
            f"{(display.bounds.width, display.bounds.height)}"
        )
    buffer = io.BytesIO()
    # optimize=True walks every PNG filter and costs seconds on slower CPUs.
    # A normal compression level keeps frames lossless and much faster.
    image.save(buffer, format="PNG", compress_level=6)
    return buffer.getvalue()
