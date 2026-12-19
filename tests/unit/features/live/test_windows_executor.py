import ast
import builtins
import inspect
import json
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
from shadow_ai.features.live.executor import LiveExecutor
from shadow_ai.features.live.windows_executor import (
    WHEEL_DELTA,
    WindowsInputBackend,
    WindowsExecutor,
    utf16_code_units,
)
from shadow_ai.platform.windows import inject as inject_module
from shadow_ai.platform.windows.inject import SendInputBackend

MONITOR = {"left": -1920, "top": 40, "width": 1920, "height": 1080}


class FakeBackend:
    """Records abstract calls and never imports or calls Win32 input APIs."""

    def __init__(self, fail_when=None):
        self.calls = []
        self.fail_when = fail_when

    def _call(self, name, *args):
        self.calls.append((name, *args))
        if self.fail_when is not None:
            error = self.fail_when(name, args)
            if error is not None:
                raise error

    def move_to(self, x, y):
        self._call("move_to", x, y)

    def click(self, button):
        self._call("click", button)

    def scroll(self, delta):
        self._call("scroll", delta)

    def type_text(self, text):
        self._call("type_text", text)

    def press_key(self, key):
        self._call("press_key", key)

    def key_down(self, key):
        self._call("key_down", key)

    def key_up(self, key):
        self._call("key_up", key)

    def release_modifiers(self):
        self._call("release_modifiers")


def make_executor(
    monitor=MONITOR,
    *,
    backend=None,
    dry_run=False,
    ids=None,
):
    backend = FakeBackend() if backend is None and not dry_run else backend
    kwargs = {"backend": backend, "dry_run": dry_run}
    if ids is not None:
        iterator = iter(ids)
        kwargs["id_factory"] = lambda: next(iterator)
    return WindowsExecutor(monitor, **kwargs)


class MappingAndClickTests(unittest.TestCase):
    def test_executor_and_fake_backend_satisfy_runtime_protocols(self):
        backend = FakeBackend()
        self.assertIsInstance(make_executor(backend=backend), LiveExecutor)
        self.assertIsInstance(backend, WindowsInputBackend)

    def test_click_uses_physical_mapping_and_button(self):
        backend = FakeBackend()
        executor = make_executor(backend=backend, ids=["act-1", "act-2"])

        first = executor.execute(ClickAction(0, 0, "left"))
        second = executor.execute(ClickAction(1000, 1000, "right"))

        self.assertEqual(backend.calls, [
            ("move_to", -1920, 40), ("click", "left"),
            ("move_to", -1, 1119), ("click", "right"),
        ])
        self.assertEqual(first["ok"], True)
        self.assertEqual(first["detail"], "Clicked left at (-1920, 40).")
        self.assertEqual(second["detail"], "Clicked right at (-1, 1119).")
        self.assertEqual(first["action_id"], "act-1")
        self.assertEqual(second["action_id"], "act-2")
        self.assertEqual([first["sequence"], second["sequence"]], [1, 2])
        self.assertEqual(first["action_type"], "click")
        self.assertEqual(first["summary"], "Click left at (0, 0)")
        self.assertEqual(first["action"], {
            "type": "click", "x": 0.0, "y": 0.0, "button": "left",
        })
        self.assertTrue(first["requires_confirmation"])
        self.assertFalse(first["dry_run"])

    def test_click_rounding_matches_shared_pixel_mapper(self):
        backend = FakeBackend()
        result = make_executor(backend=backend).execute(ClickAction(500, 500))
        self.assertTrue(result["ok"])
        self.assertEqual(backend.calls, [("move_to", -960, 580), ("click", "left")])

    def test_monitor_resolver_is_called_for_each_point_action(self):
        backend = FakeBackend()
        current = {"left": 100, "top": 10, "width": 101, "height": 51}
        resolved = []

        def monitor():
            resolved.append(dict(current))
            return current

        executor = make_executor(monitor, backend=backend)
        first = executor.execute(ClickAction(0, 0))
        current = {"left": -50, "top": -20, "width": 81, "height": 41}
        second = executor.execute(ClickAction(1000, 1000))
        self.assertTrue(first["ok"] and second["ok"])
        self.assertEqual(len(resolved), 2)
        self.assertEqual(backend.calls, [
            ("move_to", 100, 10), ("click", "left"),
            ("move_to", 30, 20), ("click", "left"),
        ])
        # Type/key actions must not need to resolve monitor geometry.
        third = executor.execute(PressKeyAction("enter"))
        self.assertTrue(third["ok"])
        self.assertEqual(len(resolved), 2)

    def test_x_y_monitor_mapping_and_center_scroll(self):
        backend = FakeBackend()
        monitor = {"x": 10, "y": 20, "width": 101, "height": 51}
        executor = make_executor(monitor, backend=backend)
        result = executor.execute(ScrollAction(3))
        self.assertTrue(result["ok"])
        self.assertEqual(backend.calls, [("move_to", 60, 45), ("scroll", 360)])
        self.assertIn("Scrolled up 3 at (60, 45).", result["detail"])
        self.assertEqual(result["action"], {
            "type": "scroll", "x": None, "y": None, "amount": 3,
        })


class ScrollAndTextTests(unittest.TestCase):
    def test_scroll_point_delta_sign_and_wheel_delta(self):
        backend = FakeBackend()
        executor = make_executor(backend=backend)
        up = executor.execute(ScrollAction(3))
        down = executor.execute(ScrollAction(-2, 0, 1000))
        self.assertEqual(WHEEL_DELTA, 120)
        self.assertEqual(backend.calls, [
            ("move_to", -960, 580), ("scroll", 360),
            ("move_to", -1920, 1119), ("scroll", -240),
        ])
        self.assertIn("Scrolled up 3", up["detail"])
        self.assertIn("Scrolled down 2", down["detail"])
        self.assertTrue(up["ok"] and down["ok"])

    def test_type_sends_exact_unicode_once_without_clipboard(self):
        backend = FakeBackend()
        text = "A😀é"
        result = make_executor(backend=backend).execute(TypeAction(text))
        self.assertTrue(result["ok"])
        self.assertEqual(backend.calls, [("type_text", text)])
        self.assertEqual(result["detail"], "Typed 3 characters (4 UTF-16 code units).")
        self.assertNotIn(text, result["detail"])
        self.assertEqual(result["action"], {"type": "type", "text": text})
        self.assertEqual(result["action_type"], "type")
        self.assertTrue(result["requires_confirmation"])

    def test_utf16_helper_encodes_bmp_astral_pairs_and_lone_surrogates(self):
        self.assertEqual(utf16_code_units("Aé"), (0x41, 0xE9))
        self.assertEqual(utf16_code_units("😀"), (0xD83D, 0xDE00))
        self.assertEqual(utf16_code_units("\ud800"), (0xD800,))
        self.assertEqual(utf16_code_units(""), ())
        self.assertTrue(all(0 <= unit <= 0xFFFF for unit in utf16_code_units("a𝄞𐐷")))

    def test_single_keys_and_chord_order(self):
        backend = FakeBackend()
        executor = make_executor(backend=backend)
        enter = executor.execute(PressKeyAction("enter"))
        chord = executor.execute(PressKeyAction("ctrl+shift+t"))
        self.assertTrue(enter["ok"] and chord["ok"])
        self.assertEqual(backend.calls, [
            ("press_key", "enter"),
            ("key_down", "ctrl"), ("key_down", "shift"),
            ("press_key", "t"),
            ("key_up", "shift"), ("key_up", "ctrl"),
        ])
        self.assertEqual(enter["detail"], "Pressed key enter.")
        self.assertEqual(chord["detail"], "Pressed key ctrl+shift+t.")
        self.assertNotIn("release_modifiers", [call[0] for call in backend.calls])

    def test_all_parser_supported_single_keys_are_forwarded_unchanged(self):
        for key in ("escape", "tab", "delete", "space", "pageup", "f12", "0"):
            if key == "0":
                # A bare digit is not a valid PressKeyAction; chord digit is.
                action = PressKeyAction("ctrl+0")
            else:
                action = PressKeyAction(key)
            backend = FakeBackend()
            result = make_executor(backend=backend).execute(action)
            with self.subTest(key=key):
                self.assertTrue(result["ok"])
                if key == "0":
                    self.assertEqual(backend.calls, [
                        ("key_down", "ctrl"), ("press_key", "0"),
                        ("key_up", "ctrl"),
                    ])
                else:
                    self.assertEqual(backend.calls, [("press_key", key)])


class ModifierCleanupTests(unittest.TestCase):
    def test_failed_modifier_down_releases_previous_modifiers_and_fallback(self):
        def fail(name, args):
            if name == "key_down" and args == ("alt",):
                return RuntimeError("alt injection rejected")
            return None

        backend = FakeBackend(fail)
        result = make_executor(backend=backend).execute(PressKeyAction("ctrl+alt+t"))
        self.assertEqual(result["ok"], False)
        self.assertIn("Input backend failed while pressing key", result["detail"])
        self.assertIn("RuntimeError", result["detail"])
        self.assertEqual(backend.calls, [
            ("key_down", "ctrl"), ("key_down", "alt"),
            ("key_up", "ctrl"), ("release_modifiers",),
        ])
        self.assertFalse(any(call[0] == "press_key" for call in backend.calls))

    def test_final_key_failure_releases_all_pressed_modifiers_in_reverse(self):
        def fail(name, args):
            if name == "press_key":
                return OSError("SendInput failed")
            return None

        backend = FakeBackend(fail)
        result = make_executor(backend=backend).execute(PressKeyAction("ctrl+shift+t"))
        self.assertEqual(result["ok"], False)
        self.assertEqual(backend.calls, [
            ("key_down", "ctrl"), ("key_down", "shift"),
            ("press_key", "t"),
            ("key_up", "shift"), ("key_up", "ctrl"),
            ("release_modifiers",),
        ])

    def test_cleanup_failure_does_not_replace_original_failure_or_crash(self):
        def fail(name, args):
            if name == "press_key":
                return RuntimeError("primary failure")
            if name == "release_modifiers":
                return OSError("fallback release failed")
            return None

        backend = FakeBackend(fail)
        result = make_executor(backend=backend).execute(PressKeyAction("ctrl+t"))
        self.assertEqual(result["ok"], False)
        self.assertIn("primary failure", result["detail"])
        self.assertEqual(backend.calls, [
            ("key_down", "ctrl"), ("press_key", "t"),
            ("key_up", "ctrl"), ("release_modifiers",),
        ])

    def test_cleanup_keyup_failure_still_attempts_fallback_and_reports_failure(self):
        def fail(name, args):
            if name == "key_up" and args == ("ctrl",):
                return RuntimeError("keyup rejected")
            return None

        backend = FakeBackend(fail)
        result = make_executor(backend=backend).execute(PressKeyAction("ctrl+t"))
        self.assertEqual(result["ok"], False)
        self.assertEqual(backend.calls, [
            ("key_down", "ctrl"), ("press_key", "t"),
            ("key_up", "ctrl"), ("release_modifiers",),
        ])


class FailureAndBoundaryTests(unittest.TestCase):
    def test_wait_finish_and_unknown_actions_are_structured_failures(self):
        backend = FakeBackend()
        executor = make_executor(backend=backend, ids=["act-wait", "act-fin", "act-bad"])
        wait = executor.execute(WaitAction(50))
        finish = executor.execute(FinishAction("Done."))
        unknown = executor.execute({"type": "click", "x": 1, "y": 1})
        for result in (wait, finish, unknown):
            with self.subTest(result=result):
                self.assertEqual(result["ok"], False)
                self.assertTrue(result["detail"])
                self.assertFalse(result["dry_run"])
                self.assertIsInstance(result["action_id"], str)
        self.assertIn("handled by LiveEngine", wait["detail"])
        self.assertIn("handled by LiveEngine", finish["detail"])
        self.assertIn("accepts only validated", unknown["detail"])
        self.assertEqual(wait["action_type"], "wait")
        self.assertEqual(unknown["action_type"], "dict")
        self.assertEqual(backend.calls, [])
        self.assertEqual([r["sequence"] for r in executor.records], [1, 2, 3])
        self.assertEqual([r["action_id"] for r in executor.records],
                         ["act-wait", "act-fin", "act-bad"])

    def test_backend_unsupported_errors_return_ok_false_not_exception(self):
        def fail(name, args):
            if name == "click":
                return NotImplementedError("backend has no click support")
            return None

        backend = FakeBackend(fail)
        result = make_executor(backend=backend).execute(ClickAction(500, 500))
        self.assertEqual(result["ok"], False)
        self.assertIn("Input backend failed while clicking", result["detail"])
        self.assertIn("NotImplementedError", result["detail"])
        self.assertEqual(backend.calls, [("move_to", -960, 580), ("click", "left")])
        self.assertEqual(result["sequence"], 1)
        self.assertEqual(executor_result_type(result), "click")

    def test_type_backend_error_does_not_echo_text_in_detail(self):
        secret = "secret-token-123"

        def fail(name, args):
            if name == "type_text":
                return RuntimeError(f"adapter dumped {args[0]}")
            return None

        backend = FakeBackend(fail)
        result = make_executor(backend=backend).execute(TypeAction(secret))
        self.assertEqual(result["ok"], False)
        self.assertIn("RuntimeError", result["detail"])
        self.assertNotIn(secret, result["detail"])
        self.assertEqual(result["action"]["text"], secret)
        self.assertEqual(backend.calls, [("type_text", secret)])

    def test_click_and_scroll_backend_failures_are_reported(self):
        for action, method in (
            (ClickAction(500, 500), "click"),
            (ScrollAction(2), "scroll"),
            (PressKeyAction("ctrl+c"), "press_key"),
        ):
            def fail(name, args, method=method):
                if name == method:
                    return RuntimeError(f"{method} rejected")
                return None

            backend = FakeBackend(fail)
            with self.subTest(method=method):
                result = make_executor(backend=backend).execute(action)
                self.assertEqual(result["ok"], False)
                self.assertIn("Input backend failed", result["detail"])
                self.assertIn("RuntimeError", result["detail"])
                if method == "press_key":
                    self.assertEqual(backend.calls, [
                        ("key_down", "ctrl"), ("press_key", "c"),
                        ("key_up", "ctrl"),
                        ("release_modifiers",),
                    ])

    def test_records_are_defensive_and_results_are_json_round_trippable(self):
        backend = FakeBackend()
        executor = make_executor(backend=backend, ids=["act-a", "act-b"])
        first = executor.execute(ClickAction(500, 500))
        first["ok"] = False
        first["action"]["x"] = 999
        self.assertEqual(executor.records[0]["ok"], True)
        self.assertEqual(executor.records[0]["action"]["x"], 500.0)
        second = executor.execute(TypeAction("text 😀"))
        self.assertEqual(json.loads(json.dumps(second)), second)
        self.assertEqual(json.loads(json.dumps(executor.records)), list(executor.records))
        self.assertIsInstance(executor.records, tuple)


def executor_result_type(result):
    return result["action_type"]


class MonitorAndConstructionTests(unittest.TestCase):
    def test_invalid_monitor_shapes_return_ok_false_and_never_call_backend(self):
        invalid = (
            {},
            {"left": 0, "top": 0, "width": 0, "height": 10},
            {"left": 0, "top": 0, "width": 10, "height": True},
            {"left": 0, "top": 0, "width": "10", "height": 10},
            {"left": 0, "width": 10, "height": 10},
        )
        for monitor in invalid:
            with self.subTest(monitor=monitor):
                backend = FakeBackend()
                executor = make_executor(monitor, backend=backend)
                for action in (ClickAction(500, 500), ScrollAction(1)):
                    result = executor.execute(action)
                    self.assertEqual(result["ok"], False)
                    self.assertIn("Monitor or coordinate error", result["detail"])
                self.assertEqual(backend.calls, [])

    def test_monitor_resolver_failure_and_none_return_are_structured(self):
        for resolver in (
            lambda: (_ for _ in ()).throw(RuntimeError("display disappeared")),
            lambda: None,
        ):
            backend = FakeBackend()
            result = make_executor(resolver, backend=backend).execute(ClickAction(1, 1))
            with self.subTest(resolver=resolver):
                self.assertEqual(result["ok"], False)
                self.assertIn("Monitor or coordinate error", result["detail"])
                self.assertEqual(backend.calls, [])

    def test_constructor_validation_raises_programmer_errors(self):
        backend = FakeBackend()
        for monitor in (None,):
            with self.subTest(monitor=monitor):
                with self.assertRaises(ValueError):
                    WindowsExecutor(monitor, backend=backend)
        for monitor in ("bad", 42, object()):
            with self.subTest(monitor=monitor):
                with self.assertRaises(TypeError):
                    WindowsExecutor(monitor, backend=backend)
        with self.assertRaises(TypeError):
            WindowsExecutor(MONITOR, backend=object())
        with self.assertRaises(TypeError):
            WindowsExecutor(MONITOR, backend=backend, dry_run=1)
        with self.assertRaises(TypeError):
            WindowsExecutor(MONITOR, backend=backend, id_factory=5)
        with self.assertRaises(ValueError):
            WindowsExecutor(
                MONITOR, backend=backend, id_factory=lambda: ""
            ).execute(WaitAction(50))


class DryRunAndIsolationTests(unittest.TestCase):
    def test_dry_run_validates_resolves_and_never_calls_backend(self):
        backend = FakeBackend()
        executor = make_executor(backend=backend, dry_run=True)
        actions = (
            ClickAction(500, 500),
            ScrollAction(-2),
            TypeAction("A😀é"),
            PressKeyAction("ctrl+c"),
        )
        results = [executor.execute(action) for action in actions]
        for result in results:
            with self.subTest(result=result):
                self.assertEqual(result["ok"], True)
                self.assertEqual(result["dry_run"], True)
                self.assertTrue(result["detail"].startswith("Dry run: would "))
        self.assertEqual(backend.calls, [])
        self.assertIn("(-960, 580)", results[0]["detail"])
        self.assertIn("3 characters (4 UTF-16 code units)", results[2]["detail"])
        self.assertNotIn("A😀é", results[2]["detail"])
        self.assertEqual(len(executor.records), 4)

    def test_dry_run_without_backend_never_constructs_real_backend(self):
        with mock.patch(
            "shadow_ai.features.live.windows_executor._default_backend",
            side_effect=AssertionError("real backend must not be constructed"),
        ) as factory:
            executor = WindowsExecutor(MONITOR, dry_run=True)
            result = executor.execute(ClickAction(500, 500))
        self.assertEqual(result["ok"], True)
        factory.assert_not_called()

    def test_fake_backend_path_does_not_import_os_modules_or_resolve_sendinput(self):
        module = inspect.getmodule(inject_module)
        tree = ast.parse(inspect.getsource(module))
        top_level_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_level_imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level_imports.add(node.module.split(".")[0])
        self.assertNotIn("ctypes", top_level_imports)
        self.assertNotIn("pyautogui", top_level_imports)
        self.assertNotIn("pyperclip", top_level_imports)

        real_import = builtins.__import__
        os_names = {"ctypes", "pyautogui", "pyperclip", "pynput", "mss", "subprocess"}

        def guarded_import(name, *args, **kwargs):
            if name.split(".")[0] in os_names:
                raise AssertionError(f"fake backend path imported {name}")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=guarded_import), mock.patch.object(
            SendInputBackend, "_get_api",
            side_effect=AssertionError("real SendInput API was resolved"),
        ) as get_api, mock.patch(
            "shadow_ai.features.live.windows_executor._default_backend",
            side_effect=AssertionError("real backend constructed"),
        ) as factory:
            backend = FakeBackend()
            executor = WindowsExecutor(MONITOR, backend=backend)
            result = executor.execute(ClickAction(500, 500))
            pressed = executor.execute(PressKeyAction("ctrl+c"))
        self.assertTrue(result["ok"] and pressed["ok"])
        get_api.assert_not_called()
        factory.assert_not_called()
        self.assertEqual(backend.calls[0], ("move_to", -960, 580))

    def test_inject_source_contains_no_clipboard_or_generated_code_paths(self):
        source = inspect.getsource(inject_module)
        for forbidden in ("pyperclip", "SetClipboardData", "OpenClipboard", "exec(", "eval("):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
