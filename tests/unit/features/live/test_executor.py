import ast
import builtins
import copy
import inspect
import json
import re
import threading
import unittest
from unittest import mock

from shadow_ai.features.live.actions import (
    ClickAction,
    FinishAction,
    PressKeyAction,
    ScrollAction,
    TypeAction,
    WaitAction,
)
from shadow_ai.features.live.executor import DryRunExecutor, LiveExecutor


class DryRunExecutorTests(unittest.TestCase):
    def test_protocol_is_runtime_checkable(self):
        self.assertIsInstance(DryRunExecutor(), LiveExecutor)

    def test_records_calls_in_order_with_json_friendly_results(self):
        actions = (
            ClickAction(500, 250),
            WaitAction(50),
            TypeAction("hello"),
            FinishAction("done"),
        )
        executor = DryRunExecutor()
        results = [executor.execute(action) for action in actions]

        self.assertEqual(len(results), len(actions))
        self.assertEqual(executor.records, tuple(results))
        for sequence, (action, result) in enumerate(zip(actions, results), start=1):
            with self.subTest(action=action):
                self.assertIs(result["ok"], True)
                self.assertTrue(result["detail"])
                self.assertTrue(result["dry_run"])
                self.assertEqual(result["sequence"], sequence)
                self.assertEqual(result["action_type"], action.type)
                self.assertEqual(result["action"], action.to_dict())
                self.assertEqual(result["summary"], executor.records[sequence - 1]["summary"])
                self.assertEqual(
                    result["requires_confirmation"],
                    action.type not in ("wait", "finish"),
                )
                self.assertRegex(result["action_id"], r"^act-[0-9a-f]{32}$")
        self.assertEqual(len({result["action_id"] for result in results}), len(results))
        self.assertEqual(json.loads(json.dumps(results)), results)

    def test_execution_does_not_import_or_dispatch_os_input(self):
        executor = DryRunExecutor()
        with mock.patch.object(
            builtins, "__import__", side_effect=AssertionError("unexpected import")
        ):
            first = executor.execute(ClickAction(1, 1))
            second = executor.execute(WaitAction(50))
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])

        source = inspect.getsource(inspect.getmodule(DryRunExecutor))
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertTrue(
            imported <= {"__future__", "copy", "threading", "typing", "uuid", "actions"},
            imported,
        )
        for name in ("pyautogui", "pyperclip", "pynput", "ctypes", "subprocess", "mss"):
            self.assertNotIn(name, imported)

    def test_records_and_returned_results_are_defensive_copies(self):
        executor = DryRunExecutor()
        result = executor.execute(ScrollAction(2, 10, 20))
        result["ok"] = False
        result["action"]["amount"] = 99
        snapshot = executor.records
        self.assertEqual(snapshot[0]["ok"], True)
        self.assertEqual(snapshot[0]["action"]["amount"], 2)
        snapshot[0]["detail"] = "changed"
        self.assertTrue(executor.records[0]["detail"].startswith("Dry run:"))
        self.assertIsInstance(executor.records, tuple)
        self.assertIsNot(snapshot, executor.records)

    def test_id_factory_makes_records_repeatable(self):
        ids = iter(("act-a", "act-b"))
        executor = DryRunExecutor(id_factory=lambda: next(ids))
        first = executor.execute(PressKeyAction("ctrl+c"))
        second = executor.execute(WaitAction(75))
        self.assertEqual([first["action_id"], second["action_id"]], ["act-a", "act-b"])
        self.assertEqual([first["sequence"], second["sequence"]], [1, 2])

    def test_id_factory_output_and_uniqueness_are_checked_before_recording(self):
        for factory in (lambda: "", lambda: None, lambda: "same"):
            with self.subTest(factory=factory):
                executor = DryRunExecutor(id_factory=factory)
                if factory() == "same":
                    executor.execute(WaitAction(50))
                    with self.assertRaises(ValueError):
                        executor.execute(WaitAction(50))
                    self.assertEqual(len(executor.records), 1)
                else:
                    with self.assertRaises(ValueError):
                        executor.execute(WaitAction(50))
                    self.assertEqual(executor.records, ())

    def test_unvalidated_actions_are_rejected_without_recording(self):
        executor = DryRunExecutor()
        for value in (None, {"type": "click", "x": 1, "y": 1}, object(),
                      "finish", 1):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    executor.execute(value)
                self.assertEqual(executor.records, ())

    def test_same_action_can_be_recorded_twice_with_distinct_ids(self):
        executor = DryRunExecutor()
        action = WaitAction(50)
        first = executor.execute(action)
        second = executor.execute(copy.deepcopy(action))
        self.assertEqual(first["action"], second["action"])
        self.assertNotEqual(first["action_id"], second["action_id"])
        self.assertEqual([first["sequence"], second["sequence"]], [1, 2])

    def test_concurrent_calls_get_unique_ids_and_contiguous_sequences(self):
        executor = DryRunExecutor()
        barrier = threading.Barrier(2)
        errors = []

        def worker():
            try:
                barrier.wait(timeout=2)
                for _ in range(25):
                    executor.execute(WaitAction(50))
            except BaseException as error:  # pragma: no cover - surface thread failures
                errors.append(error)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertFalse(errors, errors)
        records = executor.records
        self.assertEqual(len(records), 50)
        self.assertEqual([record["sequence"] for record in records], list(range(1, 51)))
        self.assertEqual(len({record["action_id"] for record in records}), 50)
        self.assertTrue(all(
            re.fullmatch(r"act-[0-9a-f]{32}", record["action_id"]) for record in records
        ))


if __name__ == "__main__":
    unittest.main()
