from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from shadow_ai.core.geometry import Rect
from shadow_ai.features.recordings.models import (
    RECORDING_FORMAT,
    RECORDING_FORMAT_VERSION,
    Frame,
    Observation,
    RecordingData,
)
from shadow_ai.features.recordings.store import write_recording
from shadow_ai.platform.windows.capture import DisplayInfo
from shadow_ai.platform.windows.input import InputEvent


class RecordingStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        display = DisplayInfo(
            id="display-1",
            name="Test display",
            bounds=Rect(0, 0, 1920, 1080),
            work_area=Rect(0, 0, 1920, 1040),
            dpi=96,
            scale_factor=1.0,
            primary=True,
        )
        frame = Frame(
            id="frame-000001",
            timestamp_ns=1_000,
            wall_time_ns=2_000,
            width=1920,
            height=1080,
            png=b"\x89PNG\r\n\x1a\nfake",
        )
        event = InputEvent(
            sequence=1,
            timestamp_ns=1_500,
            wall_time_ns=2_500,
            kind="key_down",
            vk=0x41,
            scan_code=0x1E,
            unicode="Ф",
        )
        observation = Observation(
            id="obs-000001",
            event_sequence=1,
            kind="key_down",
            timestamp_ns=1_500,
            wall_time_ns=2_500,
            display_id="display-1",
            before_frame="frame-000001",
            after_frame="frame-000001",
        )
        self.data = RecordingData(
            recording_id="test-recording",
            display=display,
            displays=(display,),
            started_at_ns=0,
            started_wall_ns=1_000,
            ended_at_ns=2_000,
            ended_wall_ns=3_000,
            frame_interval_ns=250_000_000,
            after_delay_ns=250_000_000,
            frames=(frame,),
            events=(event,),
            observations=(observation,),
            title="Тестовая запись",
            workspace_id="workspace-1",
            created_by="user-1",
        )

    def test_writes_versioned_artifacts_and_checksums(self) -> None:
        artifacts = write_recording(self.data, self.temp.name)
        root = artifacts.directory
        self.assertEqual(root.name, "test-recording")
        for name in (
            "manifest.json",
            "events.jsonl",
            "frames.jsonl",
            "observations.jsonl",
        ):
            self.assertTrue((root / name).is_file(), name)
        self.assertTrue((root / "frames" / "frame-000001.png").is_file())

        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["format"], RECORDING_FORMAT)
        self.assertEqual(manifest["version"], RECORDING_FORMAT_VERSION)
        self.assertEqual(manifest["title"], "Тестовая запись")
        self.assertEqual(manifest["workspace_id"], "workspace-1")
        self.assertEqual(manifest["created_by"], "user-1")
        self.assertEqual(manifest["counts"], {"events": 1, "frames": 1, "observations": 1})
        events_bytes = (root / "events.jsonl").read_bytes()
        self.assertEqual(
            manifest["files"]["events"]["sha256"],
            hashlib.sha256(events_bytes).hexdigest(),
        )
        event = json.loads(events_bytes.decode("utf-8"))
        self.assertEqual(event["unicode"], "Ф")
        self.assertTrue(event["injected"] is False)

    def test_observation_points_to_a_frame_file(self) -> None:
        artifacts = write_recording(self.data, self.temp.name)
        observation = json.loads(
            (artifacts.directory / "observations.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()[0]
        )
        self.assertEqual(observation["before_frame"], "frames/frame-000001.png")
        self.assertEqual(observation["after_frame"], "frames/frame-000001.png")

    def test_duplicate_recording_id_is_rejected(self) -> None:
        write_recording(self.data, self.temp.name)
        with self.assertRaises(FileExistsError):
            write_recording(self.data, self.temp.name)


if __name__ == "__main__":
    unittest.main()
