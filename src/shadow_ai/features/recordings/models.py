"""Data model for a recording and its shared artifact format."""

from __future__ import annotations

from dataclasses import dataclass

from ...platform.windows.capture import DisplayInfo
from ...platform.windows.input import InputEvent

RECORDING_FORMAT = "shadow.recording"
RECORDING_FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True)
class Frame:
    """A sampled screen image in physical pixels."""

    id: str
    timestamp_ns: int
    wall_time_ns: int
    width: int
    height: int
    png: bytes


@dataclass(frozen=True, slots=True)
class Observation:
    """One input event linked to the frames immediately before and after it."""

    id: str
    event_sequence: int
    kind: str
    timestamp_ns: int
    wall_time_ns: int
    display_id: str
    x: int | None = None
    y: int | None = None
    before_frame: str | None = None
    after_frame: str | None = None


@dataclass(frozen=True, slots=True)
class RecordingData:
    """Complete in-memory result of one recording session."""

    recording_id: str
    display: DisplayInfo
    displays: tuple[DisplayInfo, ...]
    started_at_ns: int
    started_wall_ns: int
    ended_at_ns: int
    ended_wall_ns: int
    frame_interval_ns: int
    after_delay_ns: int
    frames: tuple[Frame, ...]
    events: tuple[InputEvent, ...]
    observations: tuple[Observation, ...]
    title: str = ""
    workspace_id: str = ""
    created_by: str = ""

    @property
    def duration_ns(self) -> int:
        return max(0, self.ended_at_ns - self.started_at_ns)
