import unittest
from types import SimpleNamespace

from shadow_ai.features.runs import assess_action


def action(kind, **arguments):
    return SimpleNamespace(type=kind, arguments=arguments, thought="test")


class SafetyPolicyTests(unittest.TestCase):
    def test_normal_actions_are_allowed(self):
        for kind in ("click", "double_click", "right_click", "move_abs", "drag", "scroll", "copy", "paste", "wait", "finish"):
            with self.subTest(kind=kind):
                self.assertFalse(assess_action(action(kind)).requires_confirmation)
        self.assertFalse(assess_action(action("type", text="Привет, мир")).requires_confirmation)
        self.assertFalse(assess_action(action("hot_key", keys=["ctrl", "c"])).requires_confirmation)
        self.assertFalse(assess_action(action("press_key", key="backspace")).requires_confirmation)

    def test_system_hotkeys_require_confirmation(self):
        self.assertTrue(assess_action(action("hot_key", keys=["win", "r"])).requires_confirmation)
        self.assertTrue(assess_action(action("hot_key", keys=["alt", "f4"])).requires_confirmation)
        self.assertTrue(assess_action(action("hot_key", keys=["ctrl", "alt", "delete"])).requires_confirmation)

    def test_delete_and_suspicious_text_require_confirmation(self):
        self.assertTrue(assess_action(action("press_key", key="delete")).requires_confirmation)
        self.assertTrue(assess_action(action("type", text="powershell -enc AAAA")).requires_confirmation)
        self.assertTrue(assess_action(action("type", text="rm -rf C:\\Users")).requires_confirmation)

    def test_unknown_action_requires_confirmation(self):
        decision = assess_action(action("turn_off_computer"))
        self.assertTrue(decision.requires_confirmation)
        self.assertEqual(decision.rule, "unknown_action")
