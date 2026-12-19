"""Screen geometry shared by observations and actions.

Coordinates in this module are physical pixels unless a name says otherwise.
Physical pixel coordinates may be negative because a virtual desktop can extend
left of or above its primary display. A monitor's scale factor is metadata: it
must never be used to reinterpret a physical pixel value that came from the
same display.

Normalized points span [0, 1] from the first to the last pixel of a rectangle.
Using the last pixel (rather than the rectangle's outer edge) keeps both
endpoints representable and makes a pixel -> normalized -> pixel round trip
lossless for every valid pixel.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


def _require_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")


@dataclass(frozen=True, slots=True)
class Rect:
    """A non-empty rectangle in physical pixels.

    The origin is inclusive and the rectangle extends ``width`` / ``height``
    pixels. The far edge is therefore exclusive.
    """

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        _require_int(self.x, "x")
        _require_int(self.y, "y")
        _require_int(self.width, "width")
        _require_int(self.height, "height")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("width and height must be positive")

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def contains(self, point: "PixelPoint") -> bool:
        return self.x <= point.x < self.right and self.y <= point.y < self.bottom


@dataclass(frozen=True, slots=True)
class PixelPoint:
    """A physical pixel position in virtual-desktop coordinates."""

    x: int
    y: int

    def __post_init__(self) -> None:
        _require_int(self.x, "x")
        _require_int(self.y, "y")


@dataclass(frozen=True, slots=True)
class NormalizedPoint:
    """A position relative to a captured rectangle, with inclusive endpoints."""

    x: float
    y: float

    def __post_init__(self) -> None:
        if not (math.isfinite(self.x) and math.isfinite(self.y)):
            raise ValueError("coordinates must be finite")
        if not (0.0 <= self.x <= 1.0 and 0.0 <= self.y <= 1.0):
            raise ValueError("coordinates must be between 0 and 1")

    def to_pixel(self, bounds: Rect) -> PixelPoint:
        """Find the nearest pixel center inside ``bounds``.

        Half-way values are rounded up consistently; Python's built-in round()
        uses ties-to-even and is not suitable for this mapping.
        """
        return PixelPoint(
            x=bounds.x + math.floor(self.x * (bounds.width - 1) + 0.5),
            y=bounds.y + math.floor(self.y * (bounds.height - 1) + 0.5),
        )

    @classmethod
    def from_pixel(cls, bounds: Rect, point: PixelPoint) -> "NormalizedPoint":
        if not bounds.contains(point):
            raise ValueError("point is outside the bounds")
        return cls(
            x=(point.x - bounds.x) / max(bounds.width - 1, 1),
            y=(point.y - bounds.y) / max(bounds.height - 1, 1),
        )


@dataclass(frozen=True, slots=True)
class Monitor:
    """One display in the physical virtual-desktop coordinate space."""

    id: str
    bounds: Rect
    scale_factor: float
    primary: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("monitor id must be a non-empty string")
        if not math.isfinite(self.scale_factor) or self.scale_factor <= 0.0:
            raise ValueError("scale_factor must be finite and positive")

    def normalize(self, point: PixelPoint) -> NormalizedPoint:
        return NormalizedPoint.from_pixel(self.bounds, point)

    def denormalize(self, point: NormalizedPoint) -> PixelPoint:
        return point.to_pixel(self.bounds)


@dataclass(frozen=True, slots=True)
class MonitorLayout:
    """A set of displays with stable ids.

    Overlap is not rejected: mirrored displays can legitimately report
    overlapping physical rectangles. Monitor lookup by id is unambiguous because
    ids must be unique. The virtual desktop is the bounding rectangle of every
    monitor and can include gaps where no display exists.
    """

    monitors: tuple[Monitor, ...]

    def __post_init__(self) -> None:
        if not self.monitors:
            raise ValueError("a layout must contain at least one monitor")
        ids = [monitor.id for monitor in self.monitors]
        if len(ids) != len(set(ids)):
            raise ValueError("monitor ids must be unique")

    @classmethod
    def of(cls, *monitors: Monitor) -> "MonitorLayout":
        return cls(tuple(monitors))

    @property
    def bounds(self) -> Rect:
        left = min(monitor.bounds.x for monitor in self.monitors)
        top = min(monitor.bounds.y for monitor in self.monitors)
        right = max(monitor.bounds.right for monitor in self.monitors)
        bottom = max(monitor.bounds.bottom for monitor in self.monitors)
        return Rect(left, top, right - left, bottom - top)

    def monitor(self, monitor_id: str) -> Monitor:
        for monitor in self.monitors:
            if monitor.id == monitor_id:
                return monitor
        raise KeyError(f"unknown monitor id: {monitor_id}")

    def monitor_at(self, point: PixelPoint) -> Monitor | None:
        """Return the first display containing ``point``, if any."""
        for monitor in self.monitors:
            if monitor.bounds.contains(point):
                return monitor
        return None

    def normalize(self, monitor_id: str, point: PixelPoint) -> NormalizedPoint:
        return self.monitor(monitor_id).normalize(point)

    def denormalize(self, monitor_id: str, point: NormalizedPoint) -> PixelPoint:
        return self.monitor(monitor_id).denormalize(point)
