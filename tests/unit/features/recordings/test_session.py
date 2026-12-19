from __future__ import annotations

import unittest
from unittest.mock import patch

from shadow_ai.core.geometry import Rect
from shadow_ai.features.recordings import recorder
from shadow_ai.features.recordings.models import Frame
from shadow_ai.platform.windows.capture import DisplayInfo
from shadow_ai.platform.windows.input import InputEvent


def test_display() -> DisplayInfo:
    return DisplayInfo(
        id="display-1",
        name="Test display",
        bounds=Rect(0, 0, 1920, 1080),
        work_area=Rect(0, 0, 1920, 1040),
        dpi=96,
        scale_factor=1.0,
        primary=True,
    )


class RecordingSessionTests(unittest.TestCase):
    def test_session_keeps_events_from_the_current_capture(self) -> None:
        calls: list[str] = []
        display = test_display()
        frame = Frame(
            id="frame-000001",
            timestamp_ns=100,
            wall_time_ns=100,
            width=1920,
            height=1080,
            png=b"",
        )
        event = InputEvent(
            sequence=1,
            timestamp_ns=150,
            wall_time_ns=150,
            kind="key_down",
            vk=0x41,
            unicode="Ф",
        )

        class FakeInputCapture:
            def __init__(self, on_event):
                self._on_event = on_event
                self.running = False

            def start(self):
                calls.append("input")
                self.running = True
                self._on_event(event)

            def stop(self):
                self.running = False

            @property
            def is_running(self):
                return self.running

        class FakeFrameSampler:
            def __init__(self, _display, _interval):
                self.error = None
                self._frames = (frame,)

            @property
            def frames(self):
                return self._frames

            def start(self):
                calls.append("sampler")

            def stop(self):
                pass

        with patch.object(recorder, "list_displays", return_value=(display,)), \
             patch.object(recorder, "select_display", return_value=display), \
             patch.object(recorder, "InputCapture", FakeInputCapture), \
             patch.object(recorder, "FrameSampler", FakeFrameSampler), \
             patch.object(recorder, "_is_shadow_ai_ui_event", return_value=False):
            session = recorder.RecordingSession()
            session.start()
            data = session.stop()

        self.assertEqual(calls, ["input", "sampler"])
        self.assertEqual(len(data.events), 1)
        self.assertEqual(len(data.observations), 1)
        self.assertEqual(data.observations[0].event_sequence, 1)
        self.assertEqual(data.events[0].unicode, "Ф")

    def test_session_drops_events_aimed_at_shadow_ai_window(self) -> None:
        session = recorder.RecordingSession()
        first = InputEvent(1, 100, 100, "mouse_down", x=10, y=10)
        second = InputEvent(2, 200, 200, "mouse_down", x=500, y=300)
        with patch.object(recorder, "_is_shadow_ai_ui_event", side_effect=[True, False]):
            session._record_event(first)
            session._record_event(second)
        self.assertEqual([event.sequence for event in session._events], [2])


if __name__ == "__main__":
    unittest.main()
