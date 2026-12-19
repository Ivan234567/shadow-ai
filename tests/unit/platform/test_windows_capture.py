from __future__ import annotations

import unittest

from shadow_ai.core.geometry import Rect
from shadow_ai.platform.windows.capture import DisplayInfo, select_display


def display(
    display_id: str,
    *,
    primary: bool = False,
    x: int = 0,
    dpi: int = 96,
) -> DisplayInfo:
    return DisplayInfo(
        id=display_id,
        name=f"Monitor {display_id}",
        bounds=Rect(x, 0, 1920, 1080),
        work_area=Rect(x, 0, 1920, 1040),
        dpi=dpi,
        scale_factor=dpi / 96.0,
        primary=primary,
    )


class DisplaySelectionTests(unittest.TestCase):
    def test_primary_is_selected_by_default(self) -> None:
        secondary = display("secondary", x=1920)
        primary = display("primary", primary=True, x=-1920)
        selected = select_display((secondary, primary))
        self.assertEqual(selected.id, "primary")

    def test_explicit_display_id_wins_over_primary(self) -> None:
        secondary = display("secondary", x=1920)
        primary = display("primary", primary=True)
        selected = select_display((secondary, primary), "secondary")
        self.assertEqual(selected.id, "secondary")

    def test_first_display_is_used_when_no_primary_is_marked(self) -> None:
        selected = select_display((display("first"), display("second", x=1920)))
        self.assertEqual(selected.id, "first")

    def test_unknown_display_id_is_rejected(self) -> None:
        with self.assertRaises(LookupError):
            select_display((display("known"),), "missing")

    def test_empty_display_list_is_rejected(self) -> None:
        with self.assertRaises(LookupError):
            select_display(())

    def test_monitor_conversion_keeps_physical_geometry(self) -> None:
        source = display("left", x=-2560, dpi=144)
        monitor = source.monitor
        self.assertEqual(monitor.id, "left")
        self.assertEqual(monitor.bounds.x, -2560)
        self.assertEqual(monitor.scale_factor, 1.5)
        self.assertEqual(source.to_dict()["work_height"], 1040)


if __name__ == "__main__":
    unittest.main()
