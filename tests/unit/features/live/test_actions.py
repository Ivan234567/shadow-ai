import json
import unittest
from types import SimpleNamespace

from shadow_ai.core.geometry import Rect
from shadow_ai.features.live.actions import (
    ALLOWED_MODIFIERS,
    ALLOWED_NAMED_KEYS,
    ActionValidationError,
    ClickAction,
    FinishAction,
    PressKeyAction,
    ScrollAction,
    TypeAction,
    WaitAction,
    parse_action,
    requires_confirmation,
    summarize_action,
    to_pixels,
)


class ParseValidActionTests(unittest.TestCase):
    def test_click_defaults_to_left_and_accepts_right(self):
        left = parse_action('{"type":"click","x":500,"y":250}')
        self.assertEqual(left, ClickAction(500, 250, "left"))
        self.assertEqual(left.type, "click")
        self.assertEqual(left.to_dict(), {
            "type": "click", "x": 500.0, "y": 250.0, "button": "left",
        })

        right = parse_action('{"type":"click","x":0,"y":1000,"button":"right"}')
        self.assertEqual(right, ClickAction(0, 1000, "right"))

        fractional = parse_action('{"type":"click","x":333.25,"y":0.5}')
        self.assertEqual((fractional.x, fractional.y), (333.25, 0.5))

    def test_scroll_accepts_optional_point_and_signed_amount(self):
        plain = parse_action('{"type":"scroll","amount":3}')
        self.assertEqual(plain, ScrollAction(3))
        self.assertEqual(plain.to_dict(), {
            "type": "scroll", "x": None, "y": None, "amount": 3,
        })

        pointed = parse_action(
            '{"type":"scroll","x":999,"y":0,"amount":-10}'
        )
        self.assertEqual(pointed, ScrollAction(-10, 999, 0))
        self.assertEqual(parse_action('{"type":"scroll","amount":10}').amount, 10)
        self.assertEqual(parse_action('{"type":"scroll","amount":-1}').amount, -1)

    def test_type_accepts_unicode_newlines_and_exact_character_bound(self):
        self.assertEqual(
            parse_action('{"type":"type","text":"Привет\\nмир"}').text,
            "Привет\nмир",
        )
        text = "x" * 2000
        self.assertEqual(parse_action(json.dumps({"type": "type", "text": text})).text, text)
        self.assertEqual(parse_action('{"type":"type","text":" "}').text, " ")

    def test_press_key_accepts_named_key_and_normalizes_combo(self):
        for key in sorted(ALLOWED_NAMED_KEYS):
            with self.subTest(key=key):
                self.assertEqual(
                    parse_action(json.dumps({"type": "press_key", "key": key})).key,
                    key,
                )
        self.assertEqual(
            parse_action('{"type":"press_key","key":"  CTRL + C  "}').key,
            "ctrl+c",
        )
        for key in ("ctrl+shift+t", "alt+tab", "shift+delete", "ctrl+f1", "alt+1", "shift+a"):
            with self.subTest(key=key):
                self.assertEqual(
                    parse_action(json.dumps({"type": "press_key", "key": key})).key,
                    key,
                )

    def test_wait_accepts_inclusive_boundaries(self):
        self.assertEqual(parse_action('{"type":"wait","ms":50}'), WaitAction(50))
        self.assertEqual(parse_action('{"type":"wait","ms":5000}'), WaitAction(5000))

    def test_finish_requires_and_trims_summary(self):
        action = parse_action('{"type":"finish","summary":"  Opened the note.  "}')
        self.assertEqual(action, FinishAction("Opened the note."))
        self.assertEqual(action.to_dict(), {
            "type": "finish", "summary": "Opened the note.",
        })

    def test_every_action_dict_is_strict_json_round_trippable(self):
        actions = (
            ClickAction(1, 2, "right"),
            ScrollAction(-2, 3, 4),
            TypeAction("hello"),
            PressKeyAction("ctrl+c"),
            WaitAction(50),
            FinishAction("done"),
        )
        for action in actions:
            with self.subTest(action=action):
                encoded = json.dumps(action.to_dict(), allow_nan=False)
                self.assertEqual(parse_action(encoded), action)


class ModelTextExtractionTests(unittest.TestCase):
    def test_plain_and_json_fences_are_accepted(self):
        body = '{"type":"finish","summary":"done"}'
        for reply in (
            f"```\n{body}\n```",
            f"```json\n{body}\n```",
            f"```JSON\n{body}\n```",
            f"  ``` json \r\n{body}\r\n```  ",
        ):
            with self.subTest(reply=reply):
                self.assertEqual(parse_action(reply), FinishAction("done"))

    def test_surrounding_prose_is_ignored(self):
        for reply in (
            'Here is the next action:\n{"type":"wait","ms":75}\nThanks.',
            '{"type":"wait","ms":75}\nThat is all.',
            'Plan: {"type":"wait","ms":75}',
        ):
            with self.subTest(reply=reply):
                self.assertEqual(parse_action(reply), WaitAction(75))

    def test_braces_inside_json_strings_do_not_confuse_extraction(self):
        action = parse_action('{"type":"type","text":"a } b { c"}')
        self.assertEqual(action.text, "a } b { c")

    def test_non_string_input_is_a_type_error(self):
        for value in (None, 1, b"{}", {"type": "finish", "summary": "x"}):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    parse_action(value)


class ParseInvalidActionTests(unittest.TestCase):
    def assertInvalid(self, reply, fragment=None):
        with self.assertRaises(ActionValidationError) as raised:
            parse_action(reply)
        self.assertIsInstance(raised.exception, ValueError)
        self.assertTrue(str(raised.exception))
        if fragment is not None:
            self.assertIn(fragment.lower(), str(raised.exception).lower())

    def test_malformed_empty_and_non_object_json(self):
        for reply in (
            "", "   ", "not json", "{", "[]", '"finish"', "null", "true", "123",
            '{"type":"click","x":1,"y":1', '{"type":"click","x":1,"y":1,}',
            '[{"type":"finish","summary":"done"}]',
            '{"type":"finish","summary":"one"} {"type":"finish","summary":"two"}',
            '{"type":"finish","summary":"one"}]',
            '{"type":"finish","summary":"one"} trailing {broken',
        ):
            with self.subTest(reply=reply):
                self.assertInvalid(reply)

    def test_fences_must_be_paired_plain_or_json_and_enclose_the_reply(self):
        body = '{"type":"finish","summary":"done"}'
        for reply in (
            "```json\n" + body,
            "```python\n" + body + "\n```",
            "```json" + body + "```",
            "prose\n```json\n" + body + "\n```",
            body + "\n```",
            "```json\n" + body + "\n```\nmore",
            "```json\n" + body + "\n```\n```json\n" + body + "\n```",
        ):
            with self.subTest(reply=reply):
                self.assertInvalid(reply)

    def test_duplicate_fields_are_rejected(self):
        self.assertInvalid(
            '{"type":"wait","ms":50,"ms":5000}', "duplicate"
        )
        self.assertInvalid(
            '{"type":"click","x":1,"y":1,"button":"left","button":"right"}',
            "duplicate",
        )

    def test_nonfinite_numbers_are_rejected(self):
        for literal in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(literal=literal):
                self.assertInvalid(
                    '{"type":"click","x":' + literal + ',"y":1}', "non-finite"
                )
        self.assertInvalid('{"type":"click","x":1e999,"y":1}', "finite")
        self.assertInvalid('{"type":"click","x":1,"y":-1e999}', "finite")
        self.assertInvalid('{"type":"scroll","amount":NaN}')

    def test_missing_and_unknown_action_types_and_fields(self):
        for reply, fragment in (
            ('{"x":1,"y":1}', "missing"),
            ('{"type":1,"x":1,"y":1}', "type"),
            ('{"type":"drag","x":1,"y":1}', "unknown action type"),
            ('{"type":"finish"}', "missing"),
            ('{"type":"finish","summary":"x","approved":true}', "approved"),
            ('{"type":"click","x":1,"y":1,"command":"calc"}', "command"),
            ('{"type":"click","x":1,"y":1,"code":"print(1)"}', "code"),
            ('{"type":"type","text":"x","path":"secret.txt"}', "path"),
            ('{"type":"wait","ms":50,"next":{"type":"finish"}}', "next"),
            ('{"action_type":"click","x":1,"y":1}', "type"),
        ):
            with self.subTest(reply=reply):
                self.assertInvalid(reply, fragment)

    def test_click_values_are_strict_and_bounded(self):
        for x, y in ((-0.01, 1), (1000.01, 1), (1, -1), (1, 1001), (True, 1),
                     (1, False), ("1", 1), (1, None), ([1], 1)):
            with self.subTest(x=x, y=y):
                self.assertInvalid(
                    json.dumps({"type": "click", "x": x, "y": y}), "click"
                )
        for button in ("middle", "LEFT", "", 1, None):
            with self.subTest(button=button):
                self.assertInvalid(
                    json.dumps({"type": "click", "x": 1, "y": 1, "button": button}),
                    "button",
                )

    def test_scroll_values_are_strict_and_coordinates_are_paired(self):
        for amount in (0, 11, -11, 1.0, "1", True, None):
            with self.subTest(amount=amount):
                self.assertInvalid(
                    json.dumps({"type": "scroll", "amount": amount}), "amount"
                )
        for point in ({"x": 1}, {"y": 1}, {"x": None, "y": 0}, {"x": -1, "y": 0},
                      {"x": 0, "y": 1001}, {"x": True, "y": 0}):
            payload = {"type": "scroll", "amount": 1, **point}
            with self.subTest(point=point):
                self.assertInvalid(json.dumps(payload), "scroll")

    def test_type_text_is_a_bounded_nonempty_string(self):
        for text in ("", "x" * 2001, 1, None, ["hello"]):
            with self.subTest(text=repr(text)[:30]):
                self.assertInvalid(
                    json.dumps({"type": "type", "text": text}), "text"
                )

    def test_press_key_rejects_non_allowlisted_keys_and_combos(self):
        invalid = (
            "", "a", "1", "ctrl", "alt", "shift", "win+r", "meta+c",
            "ctrl+win+t", "ctrl+ctrl+c", "ctrl+a+b", "ctrl++c", "+c", "ctrl+",
            "ctrl+alt+delete", "alt+f4", "ctrl+shift+escape", "f13", "esc",
            "return", "printscreen", "ctrl+ж", "ctrl+alt+shift+ctrl+t",
        )
        for key in invalid:
            with self.subTest(key=key):
                self.assertInvalid(
                    json.dumps({"type": "press_key", "key": key}), "press_key"
                )
        for key in (1, None, ["ctrl", "c"]):
            with self.subTest(key=key):
                self.assertInvalid(
                    json.dumps({"type": "press_key", "key": key}), "press_key"
                )
        self.assertEqual(ALLOWED_MODIFIERS, frozenset(("ctrl", "alt", "shift")))

    def test_wait_is_an_integer_in_range(self):
        for ms in (49, 5001, -1, 50.0, "50", True, None):
            with self.subTest(ms=ms):
                self.assertInvalid(
                    json.dumps({"type": "wait", "ms": ms}), "wait.ms"
                )

    def test_finish_summary_is_bounded_nonempty_and_string(self):
        for summary in ("", "   \n\t", "x" * 501, 1, None, ["done"]):
            with self.subTest(summary=repr(summary)[:30]):
                self.assertInvalid(
                    json.dumps({"type": "finish", "summary": summary}), "summary"
                )


class DirectConstructionTests(unittest.TestCase):
    def test_dataclasses_enforce_the_same_basic_invariants(self):
        invalid = (
            lambda: ClickAction(1001, 0),
            lambda: ClickAction(float("nan"), 0),
            lambda: ClickAction(0, 0, "middle"),
            lambda: ScrollAction(0),
            lambda: ScrollAction(11),
            lambda: ScrollAction(1, x=5),
            lambda: TypeAction(""),
            lambda: TypeAction("x" * 2001),
            lambda: PressKeyAction("win+r"),
            lambda: WaitAction(49),
            lambda: WaitAction(5001),
            lambda: FinishAction("   "),
        )
        for make in invalid:
            with self.subTest(make=make):
                with self.assertRaises(ActionValidationError):
                    make()

    def test_actions_are_immutable(self):
        action = ClickAction(1, 2)
        with self.assertRaises((AttributeError, TypeError)):
            action.x = 3


class PolicyTests(unittest.TestCase):
    def test_state_mutating_actions_need_confirmation(self):
        for action in (
            ClickAction(0, 0),
            ScrollAction(1),
            TypeAction("x"),
            PressKeyAction("enter"),
        ):
            with self.subTest(action=action):
                self.assertTrue(requires_confirmation(action))

    def test_wait_and_finish_do_not_need_confirmation(self):
        self.assertFalse(requires_confirmation(WaitAction(50)))
        self.assertFalse(requires_confirmation(FinishAction("done")))

    def test_unknown_values_are_rejected(self):
        for value in (None, {"type": "click"}, object()):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    requires_confirmation(value)


class ToPixelsTests(unittest.TestCase):
    def test_endpoints_use_first_and_last_physical_pixel_with_virtual_origin(self):
        monitor = SimpleNamespace(left=-1920, top=40, width=1920, height=1080)
        self.assertEqual(to_pixels(ClickAction(0, 0), monitor), (-1920, 40))
        self.assertEqual(
            to_pixels(ClickAction(1000, 1000), monitor), (-1, 1119)
        )
        self.assertEqual(
            to_pixels(ClickAction(500, 500), monitor), (-960, 580)
        )

    def test_mapping_and_rect_like_monitor_shapes_are_supported(self):
        mapped = {"x": 100, "y": 200, "width": 100, "height": 50}
        self.assertEqual(to_pixels(ClickAction(500, 500), mapped), (150, 225))
        self.assertEqual(
            to_pixels(ClickAction(1000, 1000), mapped), (199, 249)
        )
        self.assertEqual(
            to_pixels(ClickAction(0, 1000), Rect(10, 20, 100, 50)), (10, 69)
        )
        display = SimpleNamespace(bounds=Rect(-10, -20, 101, 51))
        self.assertEqual(
            to_pixels(ClickAction(1000, 0), display), (90, -20)
        )

    def test_all_sampled_pixels_stay_inside_monitor(self):
        monitor = {"left": -1920, "top": -100, "width": 1920, "height": 1080}
        for coordinate in (0, 1, 250, 500, 750, 999, 1000):
            x, y = to_pixels(ClickAction(coordinate, coordinate), monitor)
            self.assertTrue(-1920 <= x < 0)
            self.assertTrue(-100 <= y < 980)

    def test_scroll_maps_when_point_present_and_returns_none_when_absent(self):
        monitor = SimpleNamespace(left=10, top=20, width=101, height=201)
        self.assertEqual(to_pixels(ScrollAction(1), monitor), None)
        self.assertEqual(
            to_pixels(ScrollAction(1, x=500, y=1000), monitor), (60, 220)
        )

    def test_non_point_actions_raise_type_error(self):
        monitor = {"left": 0, "top": 0, "width": 10, "height": 10}
        for action in (TypeAction("x"), PressKeyAction("enter"), WaitAction(50),
                       FinishAction("done")):
            with self.subTest(action=action):
                with self.assertRaises(TypeError):
                    to_pixels(action, monitor)

    def test_invalid_monitor_geometry_raises_validation_error(self):
        for monitor in (None, {}, SimpleNamespace(left=0, top=0, width=0, height=10),
                        SimpleNamespace(left=0, top=0, width=True, height=10),
                        SimpleNamespace(x=0, y=0, width=10)):
            with self.subTest(monitor=monitor):
                with self.assertRaises(ActionValidationError):
                    to_pixels(ClickAction(500, 500), monitor)


class SummaryTests(unittest.TestCase):
    def test_summaries_are_deterministic_and_stable(self):
        cases = (
            (ClickAction(500, 250), "Click left at (500, 250)"),
            (ClickAction(1000, 0, "right"), "Click right at (1000, 0)"),
            (ClickAction(0.5, 999.25), "Click left at (0.5, 999.25)"),
            (ScrollAction(3, 500, 250), "Scroll up 3 at (500, 250)"),
            (ScrollAction(-2), "Scroll down 2"),
            (PressKeyAction(" CTRL + C "), "Press key ctrl+c"),
            (WaitAction(500), "Wait 500 ms"),
            (FinishAction("Opened the note."), 'Finish: "Opened the note."'),
        )
        for action, expected in cases:
            with self.subTest(action=action):
                self.assertEqual(summarize_action(action), expected)
                self.assertEqual(summarize_action(action), summarize_action(action))
                self.assertNotIn("\n", summarize_action(action))

    def test_type_summary_previews_and_escapes_text(self):
        summary = summarize_action(TypeAction("hello\nworld"))
        self.assertEqual(summary, 'Type text (11 characters): "hello\\nworld"')
        self.assertNotIn("\n", summary)
        long_summary = summarize_action(TypeAction("x" * 81))
        self.assertEqual(
            long_summary, 'Type text (81 characters): "' + "x" * 80 + '…"'
        )
        self.assertNotIn("x" * 81, long_summary)

    def test_finish_summary_uses_json_escaping(self):
        self.assertEqual(
            summarize_action(FinishAction('done "now"\nok')),
            'Finish: "done \\"now\\"\\nok"',
        )

    def test_summary_rejects_unknown_values(self):
        with self.assertRaises(TypeError):
            summarize_action({"type": "finish"})


if __name__ == "__main__":
    unittest.main()
