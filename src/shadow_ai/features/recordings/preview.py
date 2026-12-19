"""Small thumbnails for a quick recording timeline in the old UI."""

from __future__ import annotations

import base64
import io

from .models import Frame, RecordingData

_PREVIEW_KINDS = frozenset({"key_down", "button_down", "wheel"})


def _thumbnail_data_url(frame: Frame, max_width: int) -> str | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(frame.png)) as image:
            image = image.convert("RGB")
            if image.width > max_width:
                image.thumbnail((max_width, 10_000))
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=72, optimize=True)
    except Exception:  # noqa: BLE001 — превью не должно ломать уже сохранённую запись
        return None
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def build_preview(
    data: RecordingData,
    *,
    limit: int = 4,
    max_width: int = 360,
) -> list[dict[str, object]]:
    """Return the latest actions with small before/after frame previews."""
    if limit <= 0:
        return []
    events = {event.sequence: event for event in data.events}
    frames = {frame.id: frame for frame in data.frames}
    selected = [obs for obs in data.observations if obs.kind in _PREVIEW_KINDS]
    if not selected:
        selected = list(data.observations)
    selected = selected[-limit:]
    cache: dict[str, str | None] = {}

    def thumbnail(frame_id: str | None) -> str | None:
        if not frame_id:
            return None
        if frame_id not in cache:
            frame = frames.get(frame_id)
            cache[frame_id] = _thumbnail_data_url(frame, max_width) if frame else None
        return cache[frame_id]

    result: list[dict[str, object]] = []
    for observation in selected:
        event = events.get(observation.event_sequence)
        result.append(
            {
                "id": observation.id,
                "kind": observation.kind,
                "offset_ms": round(
                    max(0, observation.timestamp_ns - data.started_at_ns) / 1_000_000,
                    1,
                ),
                "event": event.to_dict() if event is not None else None,
                "before_frame": observation.before_frame,
                "after_frame": observation.after_frame,
                "before": thumbnail(observation.before_frame),
                "after": thumbnail(observation.after_frame),
            }
        )
    return result
