import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from shadow_ai.features.playbooks import PlaybookError, build_gestures, load_recording

RECORDING_ID = "20261218-120000-test"


def write_recording(root: Path, workspace_id: str = "ws-test") -> Path:
    directory = root / RECORDING_ID
    (directory / "frames").mkdir(parents=True)
    Image.new("RGB", (2, 2), "white").save(directory / "frames" / "f1.png")
    Image.new("RGB", (2, 2), "black").save(directory / "frames" / "f2.png")
    manifest = {
        "recording_id": RECORDING_ID,
        "format": "shadow.recording",
        "version": 1,
        "workspace_id": workspace_id,
        "title": "Тестовая запись",
    }
    (directory / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    events = [
        {"sequence": 1, "kind": "key_down", "unicode": "a", "vk": 65, "modifiers": []},
        {"sequence": 2, "kind": "key_up", "vk": 65},
        {"sequence": 3, "kind": "key_down", "unicode": "b", "vk": 66, "modifiers": []},
        {"sequence": 4, "kind": "key_up", "vk": 66},
        {"sequence": 5, "kind": "key_down", "unicode": "\r", "vk": 13, "modifiers": []},
        {"sequence": 6, "kind": "key_up", "vk": 13},
        {"sequence": 7, "kind": "button_down", "button": "left", "x": 10, "y": 20},
        {"sequence": 8, "kind": "button_up", "button": "left", "x": 10, "y": 20},
        {"sequence": 9, "kind": "wheel", "wheel_delta": 120, "x": 10, "y": 20},
        {"sequence": 10, "kind": "wheel", "wheel_delta": 120, "x": 10, "y": 20},
        {"sequence": 11, "kind": "mouse_move", "x": 15, "y": 25},
    ]
    observations = []
    for sequence in range(1, 12):
        kind = events[sequence - 1]["kind"]
        observations.append({
            "id": f"obs-{sequence:04d}",
            "event_sequence": sequence,
            "kind": kind,
            "timestamp_ns": int(sequence * 100_000_000),
            "wall_time_ns": int(sequence * 100_000_000),
            "display_id": "display-1",
            "x": events[sequence - 1].get("x"),
            "y": events[sequence - 1].get("y"),
            "before_frame_id": "f1",
            "after_frame_id": "f2",
        })
    (directory / "events.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in events) + "\n", encoding="utf-8"
    )
    (directory / "observations.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in observations) + "\n", encoding="utf-8"
    )
    frames = [
        {"id": "f1", "path": "frames/f1.png", "width": 2, "height": 2},
        {"id": "f2", "path": "frames/f2.png", "width": 2, "height": 2},
    ]
    (directory / "frames.jsonl").write_text(
        "\n".join(json.dumps(item) for item in frames) + "\n", encoding="utf-8"
    )
    return directory


class GestureExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        write_recording(self.root)
        self.addCleanup(self.temp.cleanup)

    def test_text_key_click_scroll_and_source(self):
        recording = load_recording(self.root, RECORDING_ID, "ws-test")
        gestures = build_gestures(recording)
        self.assertEqual([g["type"] for g in gestures], ["text", "key", "click", "scroll"])
        self.assertEqual(gestures[0]["action"]["text"], "ab")
        self.assertEqual(gestures[1]["action"]["key"], "Enter")
        click = gestures[2]
        self.assertEqual(click["action"]["x"], 10)
        self.assertEqual(click["action"]["button"], "left")
        self.assertEqual(click["observation_ids"], ["obs-0007", "obs-0008"])
        self.assertEqual(click["before_frame"], "f1")
        self.assertEqual(click["after_frame"], "f2")
        self.assertEqual(gestures[3]["action"]["delta"], 240)

    def test_wrong_workspace_is_rejected(self):
        with self.assertRaises(PlaybookError):
            load_recording(self.root, RECORDING_ID, "another-workspace")

    def test_invalid_path_is_rejected(self):
        with self.assertRaises(PlaybookError):
            load_recording(self.root, "../outside", "ws-test")
