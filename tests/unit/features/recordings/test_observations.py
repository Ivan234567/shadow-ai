from __future__ import annotations

import unittest

from shadow_ai.features.recordings.models import Frame
from shadow_ai.features.recordings.recorder import build_observations
from shadow_ai.platform.windows.input import InputEvent


def make_frame(index: int, timestamp_ns: int) -> Frame:
    return Frame(
        id=f"frame-{index:06d}",
        timestamp_ns=timestamp_ns,
        wall_time_ns=timestamp_ns,
        width=100,
        height=50,
        png=b"",
    )


def make_event(sequence: int, timestamp_ns: int) -> InputEvent:
    return InputEvent(
        sequence=sequence,
        timestamp_ns=timestamp_ns,
        wall_time_ns=timestamp_ns,
        kind="key_down",
        vk=0x41,
        unicode="a",
    )


class ObservationTests(unittest.TestCase):
    def test_before_and_after_frames_are_selected_by_time(self) -> None:
        frames = (
            make_frame(1, 1_000),
            make_frame(2, 5_000),
            make_frame(3, 9_000),
        )
        events = (
            make_event(1, 2_000),
            make_event(2, 7_000),
        )
        observations = build_observations(
            events, frames, "display-1", after_delay_ns=3_000
        )
        self.assertEqual(len(observations), 2)
        self.assertEqual(observations[0].before_frame, "frame-000001")
        self.assertEqual(observations[0].after_frame, "frame-000002")
        self.assertEqual(observations[1].before_frame, "frame-000002")
        self.assertEqual(observations[1].after_frame, "frame-000003")
        self.assertEqual(observations[0].event_sequence, 1)
        self.assertEqual(observations[0].id, "obs-000001")

    def test_events_before_first_and_after_last_frame_are_clamped(self) -> None:
        frames = (make_frame(1, 1_000), make_frame(2, 2_000))
        events = (make_event(1, 0), make_event(2, 5_000))
        observations = build_observations(
            events, frames, "display-1", after_delay_ns=3_000
        )
        self.assertEqual(observations[0].before_frame, "frame-000001")
        self.assertEqual(observations[1].after_frame, "frame-000002")

    def test_no_frames_produces_no_observations(self) -> None:
        observations = build_observations(
            (make_event(1, 1_000),), (), "display-1", after_delay_ns=100
        )
        self.assertEqual(observations, ())


if __name__ == "__main__":
    unittest.main()
