from __future__ import annotations

import math
import unittest

from shadow_ai.core.geometry import (
    Monitor,
    MonitorLayout,
    NormalizedPoint,
    PixelPoint,
    Rect,
)


class RectTests(unittest.TestCase):
    def test_contains_is_inclusive_at_origin_and_exclusive_at_far_edge(self) -> None:
        bounds = Rect(100, 200, 1920, 1080)

        self.assertTrue(bounds.contains(PixelPoint(100, 200)))
        self.assertTrue(bounds.contains(PixelPoint(2019, 1279)))
        self.assertFalse(bounds.contains(PixelPoint(99, 200)))
        self.assertFalse(bounds.contains(PixelPoint(100, 199)))
        self.assertFalse(bounds.contains(PixelPoint(2020, 1279)))
        self.assertFalse(bounds.contains(PixelPoint(2019, 1280)))

    def test_rejects_empty_dimensions_and_non_integers(self) -> None:
        with self.assertRaises(ValueError):
            Rect(0, 0, 0, 1)
        with self.assertRaises(ValueError):
            Rect(0, 0, 1, 0)
        with self.assertRaises(TypeError):
            Rect(0, 0, 1.5, 1)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            Rect(False, 0, 1, 1)  # type: ignore[arg-type]


class NormalizedPointTests(unittest.TestCase):
    def test_maps_corners_to_first_and_last_pixels(self) -> None:
        bounds = Rect(10, 20, 1920, 1080)

        self.assertEqual(NormalizedPoint(0.0, 0.0).to_pixel(bounds), PixelPoint(10, 20))
        self.assertEqual(NormalizedPoint(1.0, 1.0).to_pixel(bounds), PixelPoint(1929, 1099))

    def test_pixel_round_trip_is_lossless(self) -> None:
        bounds = Rect(-1920, 0, 1920, 1080)
        for x in (0, 1, 959, 960, 1918, 1919):
            for y in (0, 1, 539, 540, 1078, 1079):
                point = PixelPoint(-1920 + x, y)
                normalized = NormalizedPoint.from_pixel(bounds, point)
                self.assertEqual(normalized.to_pixel(bounds), point)

    def test_one_pixel_axis_is_well_defined(self) -> None:
        bounds = Rect(-1, -2, 1, 1)
        self.assertEqual(NormalizedPoint(1.0, 1.0).to_pixel(bounds), PixelPoint(-1, -2))
        self.assertEqual(
            NormalizedPoint.from_pixel(bounds, PixelPoint(-1, -2)),
            NormalizedPoint(0.0, 0.0),
        )

    def test_rejects_out_of_range_and_non_finite_coordinates(self) -> None:
        for x, y in (
            (-0.01, 0.5),
            (1.01, 0.5),
            (0.5, -0.01),
            (0.5, 1.01),
            (math.nan, 0.5),
            (0.5, math.inf),
        ):
            with self.subTest(x=x, y=y):
                with self.assertRaises(ValueError):
                    NormalizedPoint(x, y)

    def test_rejects_points_outside_bounds(self) -> None:
        with self.assertRaises(ValueError):
            NormalizedPoint.from_pixel(Rect(0, 0, 4, 4), PixelPoint(4, 0))


class MonitorTests(unittest.TestCase):
    def test_monitor_round_trip_uses_physical_pixels(self) -> None:
        monitor = Monitor(
            id=r"\\.\DISPLAY3",
            bounds=Rect(3840, 0, 1920, 1080),
            scale_factor=1.25,
            primary=False,
        )
        point = PixelPoint(4032, 540)

        normalized = monitor.normalize(point)

        self.assertEqual(monitor.denormalize(normalized), point)
        # A normalized coordinate is not divided by the scale factor. The
        # point is a physical pixel on a physically sized 1920px-wide display.
        self.assertAlmostEqual(normalized.x, 192 / 1919, places=12)
        self.assertNotAlmostEqual(normalized.x, 192 / 1919 / 1.25, places=6)

    def test_rejects_invalid_scale(self) -> None:
        for amount in (0.0, -1.0, math.nan, math.inf):
            with self.assertRaises(ValueError):
                Monitor("display", Rect(0, 0, 1, 1), amount)

    def test_rejects_empty_id(self) -> None:
        with self.assertRaises(ValueError):
            Monitor("", Rect(0, 0, 1, 1), 1.0)


class MonitorLayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        self.primary = Monitor("primary", Rect(0, 0, 1920, 1080), 1.0, primary=True)
        self.left = Monitor("left", Rect(-1920, 0, 1920, 1080), 1.0)
        self.above = Monitor("above", Rect(0, -1200, 1920, 1200), 1.0)
        self.layout = MonitorLayout.of(self.primary, self.left, self.above)

    def test_virtual_bounds_handle_negative_origin(self) -> None:
        self.assertEqual(self.layout.bounds, Rect(-1920, -1200, 3840, 2280))

    def test_layout_requires_unique_ids_and_a_monitor(self) -> None:
        with self.assertRaises(ValueError):
            MonitorLayout((self.primary, self.primary))
        with self.assertRaises(ValueError):
            MonitorLayout(())

    def test_unknown_monitor_and_gap_behaviour(self) -> None:
        with self.assertRaises(KeyError):
            self.layout.monitor("missing")
        self.assertIsNone(self.layout.monitor_at(PixelPoint(2500, 100)))
        self.assertEqual(self.layout.monitor_at(PixelPoint(-1, 0)), self.left)

    def test_normalize_and_denormalize_through_layout(self) -> None:
        point = PixelPoint(-960, 540)

        normalized = self.layout.normalize("left", point)

        self.assertEqual(self.layout.denormalize("left", normalized), point)


if __name__ == "__main__":
    unittest.main()
