from __future__ import annotations

import unittest

from shadow_ai.platform.windows.input import InputEvent, _mouse_event_fields


class InputEventTests(unittest.TestCase):
    def test_unicode_and_injection_are_serializable(self) -> None:
        event = InputEvent(
            sequence=7,
            timestamp_ns=1_000,
            wall_time_ns=2_000,
            kind="key_down",
            injected=True,
            modifiers=("shift",),
            vk=0x41,
            scan_code=0x1E,
            unicode="Ф",
        )
        data = event.to_dict()
        self.assertEqual(data["sequence"], 7)
        self.assertEqual(data["unicode"], "Ф")
        self.assertTrue(data["injected"])
        self.assertEqual(data["modifiers"], ["shift"])

    def test_mouse_wheel_and_side_button_mapping(self) -> None:
        kind, button, axis, delta = _mouse_event_fields(0x020A, 120 << 16)
        self.assertEqual((kind, button, axis, delta), ("wheel", None, "vertical", 120))

        kind, button, axis, delta = _mouse_event_fields(
            0x020E, (-120 & 0xFFFF) << 16
        )
        self.assertEqual((kind, button, axis, delta), ("wheel", None, "horizontal", -120))

        kind, button, _, _ = _mouse_event_fields(0x020B, 2 << 16)
        self.assertEqual((kind, button), ("button_down", "x2"))

        kind, button, _, _ = _mouse_event_fields(0x020C, 1 << 16)
        self.assertEqual((kind, button), ("button_up", "x1"))

    def test_mouse_move_and_unknown_message(self) -> None:
        self.assertEqual(_mouse_event_fields(0x0200, 0)[0], "mouse_move")
        self.assertEqual(_mouse_event_fields(0x9999, 0), (None, None, None, 0))


if __name__ == "__main__":
    unittest.main()
