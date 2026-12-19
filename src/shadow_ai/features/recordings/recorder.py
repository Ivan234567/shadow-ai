"""Frame sampling and the recording session that produces observations."""

from __future__ import annotations

import ctypes
import os
import threading
import time
import uuid
from bisect import bisect_left, bisect_right
from ctypes import wintypes

from ...platform.windows.capture import (
    DisplayInfo,
    capture_display,
    list_displays,
    select_display,
)
from ...platform.windows.input import InputCapture, InputEvent
from .models import Frame, Observation, RecordingData


def _window_pid(hwnd: int) -> int:
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except Exception:  # noqa: BLE001
        return 0


def _own_process_ids() -> set[int]:
    """The UI process and its WebView2 children (recording runs in server/dev)."""
    try:
        import psutil
        owner = int(os.environ.get("SHADOW_UI_PID") or os.getpid())
        process = psutil.Process(owner)
        return {owner, *(child.pid for child in process.children(recursive=True))}
    except Exception:  # noqa: BLE001
        return {os.getpid()}


def _is_shadow_ai_ui_event(event: InputEvent, own_pids: set[int] | None = None) -> bool:
    """True for input aimed at our own window (record/stop controls, etc.)."""
    try:
        user32 = ctypes.windll.user32
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetForegroundWindow.restype = wintypes.HWND
        # Mouse kinds are "mouse_move", "button_down", "button_up", "wheel";
        # coordinates are the reliable common marker for them.
        if event.x is not None and event.y is not None:
            hwnd = user32.WindowFromPoint(wintypes.POINT(int(event.x), int(event.y)))
            root = user32.GetAncestor(hwnd, 2)  # GA_ROOT
            if root:
                hwnd = root
        elif event.kind.startswith("key"):
            hwnd = user32.GetForegroundWindow()
        else:
            return False
    except Exception:  # noqa: BLE001
        return False
    return bool(hwnd) and _window_pid(int(hwnd)) in (own_pids or {os.getpid()})


class FrameSampler:
    """Capture the selected display at a fixed cadence on its own thread."""

    def __init__(self, display: DisplayInfo, interval_s: float = 0.25) -> None:
        if interval_s <= 0:
            raise ValueError("interval_s must be positive")
        self._display = display
        self._interval_s = float(interval_s)
        self._lock = threading.Lock()
        self._frames: list[Frame] = []
        self._error: str | None = None
        self._stop = threading.Event()
        self._first = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def frames(self) -> tuple[Frame, ...]:
        with self._lock:
            return tuple(self._frames)

    @property
    def error(self) -> str | None:
        with self._lock:
            return self._error

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError("frame sampler is already running")
        self._stop.clear()
        self._first.clear()
        with self._lock:
            self._frames.clear()
            self._error = None
        self._thread = threading.Thread(
            target=self._run,
            name="shadow-frame-sampler",
            daemon=True,
        )
        self._thread.start()
        if not self._first.wait(12.0):
            self.stop(timeout=12.0)
            raise RuntimeError("first frame was not captured in time")
        if self.error:
            error = self.error
            self.stop(timeout=12.0)
            raise RuntimeError(error)

    def stop(self, timeout: float = 12.0) -> None:
        self._stop.set()
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
            if thread.is_alive():
                raise RuntimeError("frame sampler thread did not stop")
        with self._lock:
            self._thread = None

    def _run(self) -> None:
        try:
            next_at = time.perf_counter()
            while not self._stop.is_set():
                captured = capture_display(self._display.id)
                timestamp_ns = time.perf_counter_ns()
                wall_time_ns = time.time_ns()
                with self._lock:
                    frame = Frame(
                        id=f"frame-{len(self._frames) + 1:06d}",
                        timestamp_ns=timestamp_ns,
                        wall_time_ns=wall_time_ns,
                        width=captured.width,
                        height=captured.height,
                        png=captured.png,
                    )
                    self._frames.append(frame)
                self._first.set()

                next_at += self._interval_s
                delay = max(0.0, next_at - time.perf_counter())
                self._stop.wait(delay)
        except Exception as error:  # noqa: BLE001 — ошибка кадра должна дойти до сессии
            with self._lock:
                self._error = str(error) or error.__class__.__name__
            self._first.set()


def build_observations(
    events: tuple[InputEvent, ...],
    frames: tuple[Frame, ...],
    display_id: str,
    after_delay_ns: int,
) -> tuple[Observation, ...]:
    """Link each input event to the latest previous and first later frame."""
    if not frames:
        return tuple()
    times = [frame.timestamp_ns for frame in frames]
    observations: list[Observation] = []
    for index, event in enumerate(events):
        before_index = bisect_right(times, event.timestamp_ns) - 1
        if before_index < 0:
            before_index = 0
        after_index = bisect_left(times, event.timestamp_ns + after_delay_ns)
        if after_index >= len(frames):
            after_index = len(frames) - 1
        observations.append(
            Observation(
                id=f"obs-{index + 1:06d}",
                event_sequence=event.sequence,
                kind=event.kind,
                timestamp_ns=event.timestamp_ns,
                wall_time_ns=event.wall_time_ns,
                display_id=display_id,
                x=event.x,
                y=event.y,
                before_frame=frames[before_index].id,
                after_frame=frames[after_index].id,
            )
        )
    return tuple(observations)


class RecordingSession:
    """Own one input capture, one frame sampler and the resulting observations."""

    def __init__(
        self,
        *,
        display_id: str | None = None,
        frame_interval_s: float = 0.25,
        after_delay_s: float = 0.25,
        recording_id: str | None = None,
        title: str = "",
        workspace_id: str = "",
        created_by: str = "",
    ) -> None:
        if frame_interval_s <= 0 or after_delay_s < 0:
            raise ValueError("invalid recording timing")
        self._display_id = display_id
        self._frame_interval_ns = int(round(frame_interval_s * 1_000_000_000))
        self._after_delay_ns = int(round(after_delay_s * 1_000_000_000))
        self._recording_id = recording_id or (
            time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        )
        self._title = title
        self._workspace_id = workspace_id
        self._created_by = created_by
        self._lock = threading.Lock()
        self._active = False
        self._display: DisplayInfo | None = None
        self._displays: tuple[DisplayInfo, ...] = ()
        self._sampler: FrameSampler | None = None
        self._input: InputCapture | None = None
        self._events: list[InputEvent] = []
        self._started_at_ns = 0
        self._started_wall_ns = 0
        self._own_pids: set[int] = set()

    @property
    def recording_id(self) -> str:
        return self._recording_id

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._active

    @property
    def started_at_ns(self) -> int:
        return self._started_at_ns

    @property
    def started_wall_ns(self) -> int:
        return self._started_wall_ns

    def start(self) -> None:
        with self._lock:
            if self._active:
                raise RuntimeError("recording is already active")
        displays = list_displays()
        display = select_display(displays, self._display_id)
        sampler = FrameSampler(display, self._frame_interval_ns / 1_000_000_000)
        with self._lock:
            self._started_at_ns = time.perf_counter_ns()
            self._started_wall_ns = time.time_ns()
            self._events = []
            self._own_pids = _own_process_ids()
        input_capture = InputCapture(self._record_event)
        with self._lock:
            self._input = input_capture
        try:
            # Install input hooks first: waiting for the first screenshot can
            # take a few hundred milliseconds, and those presses must not be lost.
            input_capture.start()
            sampler.start()
        except Exception:
            try:
                input_capture.stop()
            except Exception:  # noqa: BLE001 — сохранить исходную ошибку запуска
                pass
            try:
                sampler.stop()
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self._input = None
                self._active = False
            raise
        with self._lock:
            self._display = display
            self._displays = displays
            self._sampler = sampler
            self._active = True

    def _record_event(self, event: InputEvent) -> None:
        if _is_shadow_ai_ui_event(event, self._own_pids):
            return
        with self._lock:
            self._events.append(event)

    def stop(self) -> RecordingData:
        with self._lock:
            if not self._active:
                raise RuntimeError("recording is not active")
            input_capture = self._input
            sampler = self._sampler
            display = self._display
            displays = self._displays
            events = list(self._events)
            self._active = False
        try:
            if input_capture is not None:
                input_capture.stop()
        finally:
            if sampler is not None:
                sampler.stop()
        ended_at_ns = time.perf_counter_ns()
        ended_wall_ns = time.time_ns()
        if sampler is not None and sampler.error:
            raise RuntimeError(f"frame capture failed: {sampler.error}")
        if display is None or sampler is None:
            raise RuntimeError("recording was not initialized")
        frames = sampler.frames
        observations = build_observations(
            tuple(events),
            frames,
            display.id,
            self._after_delay_ns,
        )
        with self._lock:
            self._input = None
            self._sampler = None
            self._events = []
        return RecordingData(
            recording_id=self._recording_id,
            display=display,
            displays=displays,
            started_at_ns=self._started_at_ns,
            started_wall_ns=self._started_wall_ns,
            ended_at_ns=ended_at_ns,
            ended_wall_ns=ended_wall_ns,
            frame_interval_ns=self._frame_interval_ns,
            after_delay_ns=self._after_delay_ns,
            frames=frames,
            events=tuple(events),
            observations=observations,
            title=self._title,
            workspace_id=self._workspace_id,
            created_by=self._created_by,
        )
