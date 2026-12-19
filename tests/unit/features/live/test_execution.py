import json
import tempfile
import unittest
from pathlib import Path

from shadow_ai.agent import FakeAgent
from shadow_ai.features.live.execution import LiveExecutionError, LiveExecutionService
from shadow_ai.features.live.executor import DryRunExecutor


class FakeDisplay:
    def __init__(self):
        self.left, self.top, self.width, self.height = 10, 20, 100, 80

    def to_dict(self):
        return {"id": "display-1", "left": 10, "top": 20, "width": 100, "height": 80}


class FakeCapture:
    def __init__(self):
        self.png = b"\x89PNG\r\n\x1a\nfake-live-png"
        self.width, self.height = 100, 80
        self.display = FakeDisplay()


class Planner:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def __call__(self, goal, observation, history):
        self.calls += 1
        return self.replies.pop(0)


class LiveExecutionServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.agent = FakeAgent()
        self.agent.start_live()
        self.capture = FakeCapture()

    def tearDown(self):
        self.temp.cleanup()

    def _service(self, replies, executor=None, start_thread=False):
        executor = executor or DryRunExecutor()
        planner = Planner(replies)
        service = LiveExecutionService(
            self.root,
            None,
            lambda workspace_id: self.agent,
            executor_factory=lambda monitor: executor,
            capture_fn=lambda monitor_id: self.capture,
            planner=planner,
            start_thread=start_thread,
        )
        return service, executor, planner

    def test_click_runs_without_confirmation_then_finish(self):
        service, executor, planner = self._service([
            json.dumps({"type": "click", "x": 500, "y": 500}),
            json.dumps({"type": "finish", "summary": "Нажал кнопку."}),
        ])
        record = service.start("ws-1", "Нажми кнопку", created_by="u")
        self.assertEqual(record["status"], "queued")
        final = service.process_now(record["id"])
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["summary"], "Нажал кнопку.")
        self.assertEqual(final["step_count"], 2)
        self.assertEqual([s["action_type"] for s in final["steps"]], ["click", "finish"])
        self.assertEqual(len(executor.records), 1)
        self.assertEqual(service.list("ws-1")[0]["status"], "done")
        loaded = LiveExecutionService(self.root, None, lambda ws: self.agent)
        self.assertEqual(loaded.list("ws-1")[0]["summary"], "Нажал кнопку.")

    def test_stop_before_worker_runs(self):
        service, executor, planner = self._service([
            json.dumps({"type": "finish", "summary": "Готово."}),
        ])
        record = service.start("ws-1", "Ничего не делай")
        self.assertEqual(service.stop_active("ws-1", "Сеанс остановлен"), 1)
        after = service.process_now(record["id"])
        self.assertEqual(after["status"], "stopped")
        self.assertEqual(planner.calls, 0)
        self.assertEqual(len(executor.records), 0)

    def test_second_active_execution_is_rejected(self):
        service2, _, _ = self._service([
            json.dumps({"type": "finish", "summary": "Готово."}),
        ])
        first = service2.start("ws-1", "Первая задача")
        with self.assertRaises(LiveExecutionError):
            service2.start("ws-1", "Вторая задача")
        service2.process_now(first["id"])


if __name__ == "__main__":
    unittest.main()
