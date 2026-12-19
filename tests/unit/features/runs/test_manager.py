import json
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from shadow_ai.features.runs import RunError, RunManager


class FakePlaybooks:
    def get(self, workspace_id, playbook_id):
        if playbook_id != "pb-test":
            return None
        return {
            "id": playbook_id,
            "workspace_id": workspace_id,
            "title": "Тестовый регламент",
            "versions": [{"id": "pv-test", "version": 1}],
        }

    def render(self, workspace_id, playbook_id, version_id=None, values=None):
        return {"goal": "Тест", "steps": [{"title": "Шаг", "instruction": "Сделать", "expected": "Готово"}]}


class RunManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.data_root = self.root / "v2"
        self.addCleanup(self.temp.cleanup)

    def _runner(self, sleep_seconds=0.0):
        script = self.root / "fake_runner.py"
        payload = textwrap.dedent(
            f"""
            import json, sys, time
            from pathlib import Path
            run_id = sys.argv[1]
            path = Path({str(self.data_root / "runs")!r}) / run_id / "run.json"
            time.sleep({sleep_seconds!r})
            record = json.loads(path.read_text(encoding="utf-8"))
            record["status"] = "done"
            record["finished_at"] = "2026-01-01T00:00:00+00:00"
            path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            """
        )
        script.write_text(payload, encoding="utf-8")
        return script

    def test_start_active_lock_and_finish(self):
        manager = RunManager(self.data_root, FakePlaybooks(), runner_script=self._runner(0.6))
        record = manager.start("ws-test", "pb-test", created_by="user-1")
        self.assertEqual(record["status"], "starting")
        self.assertTrue(manager.is_active())
        with self.assertRaises(RunError):
            manager.start("ws-test", "pb-test", created_by="user-1")
        deadline = time.time() + 5
        final = None
        while time.time() < deadline:
            final = manager.get("ws-test", record["id"])
            if final and final["status"] == "done":
                break
            time.sleep(0.05)
        self.assertIsNotNone(final)
        self.assertEqual(final["status"], "done")
        process_deadline = time.time() + 5
        while time.time() < process_deadline and any(
            process.poll() is None for process in manager._processes.values()
        ):
            time.sleep(0.05)
        self.assertEqual(manager.list("ws-test")[0]["steps_count"], 0)
        self.assertFalse(manager.is_active())
        self.assertEqual(manager.list("other-workspace"), [])

    def test_start_unknown_playbook_rejected(self):
        manager = RunManager(self.data_root, FakePlaybooks(), runner_script=self._runner())
        with self.assertRaises(Exception):
            manager.start("ws-test", "missing")

    def test_stop_active_marks_stop_file(self):
        manager = RunManager(self.data_root, FakePlaybooks(), runner_script=self._runner(0.6))
        record = manager.start("ws-test", "pb-test", created_by="user-1")
        self.assertEqual(manager.stop_active("user-1"), 1)
        self.assertTrue((self.data_root / "runs" / record["id"] / "stop.json").exists())
        deadline = time.time() + 5
        while time.time() < deadline and any(
            process.poll() is None for process in manager._processes.values()
        ):
            time.sleep(0.05)
        self.assertFalse(manager.is_active())
