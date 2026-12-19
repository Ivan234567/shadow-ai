import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from shadow_ai.features.playbooks import PlaybookError, PlaybookService, build_gestures, load_recording

RECORDING_ID = "20261218-120001-click"


def write_click_recording(root: Path) -> None:
    directory = root / RECORDING_ID
    (directory / "frames").mkdir(parents=True)
    Image.new("RGB", (2, 2), "white").save(directory / "frames" / "f1.png")
    Image.new("RGB", (2, 2), "black").save(directory / "frames" / "f2.png")
    (directory / "manifest.json").write_text(json.dumps({
        "recording_id": RECORDING_ID, "format": "shadow.recording", "version": 1,
        "workspace_id": "ws-test", "title": "Открыть раздел",
    }, ensure_ascii=False), encoding="utf-8")
    events = [
        {"sequence": 1, "kind": "button_down", "button": "left", "x": 10, "y": 20},
        {"sequence": 2, "kind": "button_up", "button": "left", "x": 10, "y": 20},
    ]
    observations = [
        {"id": "obs-0001", "event_sequence": 1, "kind": "button_down", "timestamp_ns": 100,
         "display_id": "display-1", "x": 10, "y": 20, "before_frame_id": "f1", "after_frame_id": "f1"},
        {"id": "obs-0002", "event_sequence": 2, "kind": "button_up", "timestamp_ns": 200,
         "display_id": "display-1", "x": 10, "y": 20, "before_frame_id": "f1", "after_frame_id": "f2"},
    ]
    (directory / "events.jsonl").write_text("\n".join(json.dumps(x) for x in events) + "\n", encoding="utf-8")
    (directory / "observations.jsonl").write_text("\n".join(json.dumps(x) for x in observations) + "\n", encoding="utf-8")
    frames = [
        {"id": "f1", "path": "frames/f1.png", "width": 2, "height": 2},
        {"id": "f2", "path": "frames/f2.png", "width": 2, "height": 2},
    ]
    (directory / "frames.jsonl").write_text("\n".join(json.dumps(x) for x in frames) + "\n", encoding="utf-8")


class FakeProvider:
    def __init__(self):
        self.calls = []

    def resolve_chain(self, role):
        return [SimpleNamespace(profile=SimpleNamespace(label="Fake"), model="fake", api_key="")]

    def complete(self, role, messages, *, timeout=120.0, max_tokens=None):
        self.calls.append(role)
        if role == "vision":
            payload = {"title": "Клик по кнопке", "instruction": "Кликните по кнопке.",
                       "expected": "Раздел открыт."}
        elif role == "planner":
            payload = {
                "goal": "Открыть раздел",
                "steps": [{"gestures": [0], "title": "Клик по кнопке", "instruction": "Кликните по кнопке.",
                           "expected": "Раздел открыт."}],
                "parameters": [],
            }
        else:
            payload = {"ok": True, "issues": []}
        return json.dumps(payload, ensure_ascii=False), {"prompt_tokens": 1, "completion_tokens": 1}


class PlaybookServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.recordings = self.root / "recordings"
        self.recordings.mkdir()
        write_click_recording(self.recordings)
        self.addCleanup(self.temp.cleanup)

    def service(self, provider=None):
        return PlaybookService(self.root / "v2", self.recordings, provider or FakeProvider())

    def test_generate_versions_source_and_review(self):
        fake = FakeProvider()
        service = self.service(fake)
        record = service.generate_from_recording(RECORDING_ID, "ws-test", "user-1")
        self.assertEqual(fake.calls, ["vision", "planner", "checker"])
        self.assertEqual(record["status"], "draft")
        self.assertEqual(record["source_recording_id"], RECORDING_ID)
        self.assertEqual(len(record["versions"]), 1)
        latest = record["latest"]
        self.assertEqual(len(latest["steps"]), 1)
        self.assertEqual(latest["steps"][0]["source"]["observation_ids"], ["obs-0001", "obs-0002"])
        self.assertEqual(latest["steps"][0]["source"]["frames"][0]["before_frame"], "f1")
        self.assertTrue(latest["review"]["ok"])
        self.assertEqual(latest["steps"][0]["actions"][0]["x"], 10)

        source = load_recording(self.recordings, RECORDING_ID, "ws-test")
        gestures = build_gestures(source)
        self.assertEqual(len(gestures), 1)

        same = {key: latest[key] for key in ("goal", "steps", "parameters", "defaults")}
        updated = service.add_version("ws-test", record["id"], same, note="same")
        self.assertEqual(len(updated["versions"]), 1)

        manual = service.add_version("ws-test", record["id"], {
            "goal": "Ввести {текст}",
            "steps": [{"title": "Ввод", "instruction": "Введите {текст}", "expected": "Текст появился."}],
        }, note="manual")
        self.assertEqual(len(manual["versions"]), 2)
        self.assertEqual(manual["latest"]["parameters"][0]["name"], "текст")
        rendered = service.render("ws-test", record["id"], values={"текст": "Привет"})
        self.assertEqual(rendered["goal"], "Ввести Привет")
        self.assertEqual(rendered["steps"][0]["instruction"], "Введите Привет")
        self.assertIn("v1", service.diff_versions("ws-test", record["id"], manual["versions"][0]["id"], manual["versions"][1]["id"]))

        self.assertEqual(len(service.list("ws-test")), 1)
        self.assertEqual(service.list("other-workspace"), [])
        service.set_status("ws-test", record["id"], "published")
        self.assertEqual(service.get("ws-test", record["id"])["status"], "published")

    def test_generation_rejects_foreign_workspace(self):
        service = self.service()
        with self.assertRaises(PlaybookError):
            service.generate_from_recording(RECORDING_ID, "other-workspace", "user-1")
