import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from shadow_ai.features.runs import RunAborted, RunRuntime, RunStore


def make_run(store, status="starting"):
    record = store.create(
        "ws-test", "pb-test", "pv-test", title="Тест", goal="Проверить",
        params={}, max_steps=5, timeout_seconds=3600, created_by="user-1", version_number=1,
    )
    record["status"] = status
    store.save(record)
    return record


def click():
    return SimpleNamespace(type="click", arguments={"button": "left", "coordinate": [10, 20]}, thought="клик")


def risky():
    return SimpleNamespace(type="hot_key", arguments={"keys": ["win", "r"]}, thought="открыть")


class RunRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = RunStore(self.root / "runs")
        self.addCleanup(self.temp.cleanup)

    def runtime(self):
        record = make_run(self.store)
        runtime = RunRuntime(self.store, record["id"])
        runtime.start()
        return runtime

    def test_step_decision_evidence_and_status(self):
        runtime = self.runtime()
        step = runtime.begin_action(click(), None)
        self.assertEqual(step["decision"], "allowed")
        self.assertEqual(step["status"], "executing")
        self.assertEqual(step["action"]["coordinate"], [10, 20])
        runtime.mark_executed(step)
        runtime.complete_step(step, "клик сработал", None)
        saved = self.store.get("ws-test", runtime.run_id)
        self.assertEqual(saved["steps"][0]["status"], "done")
        self.assertEqual(saved["steps"][0]["outcome"], "клик сработал")
        self.assertEqual(saved["status"], "running")

    def test_global_stop_checkpoint(self):
        runtime = self.runtime()
        runtime.begin_action(click(), None)
        self.assertTrue(self.store.request_stop(runtime.run_id, "user-1"))
        with self.assertRaises(RunAborted) as caught:
            runtime.checkpoint()
        self.assertEqual(caught.exception.status, "stopped")

    def test_risky_action_runs_without_confirmation(self):
        runtime = self.runtime()
        step = runtime.begin_action(risky(), None)
        self.assertEqual(step["decision"], "allowed")
        self.assertEqual(step["status"], "executing")
        saved = self.store.get_any(runtime.run_id)
        self.assertEqual(saved["status"], "running")
        self.assertEqual(saved.get("confirmations"), [])
