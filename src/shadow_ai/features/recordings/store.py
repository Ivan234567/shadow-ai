"""Write a recording as a versioned, checksummed artifact directory."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .models import RECORDING_FORMAT, RECORDING_FORMAT_VERSION, RecordingData

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True, slots=True)
class RecordingArtifacts:
    recording_id: str
    directory: Path
    manifest: dict[str, object]


def _utc(timestamp_ns: int) -> str:
    return datetime.fromtimestamp(timestamp_ns / 1_000_000_000, tz=timezone.utc).isoformat()


def _jsonl(records: list[dict[str, object]]) -> bytes:
    return "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        for record in records
    ).encode("utf-8")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_info(temp: Path, path: Path, relative: str) -> dict[str, object]:
    return {
        "path": relative,
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def write_recording(data: RecordingData, root: Path | str) -> RecordingArtifacts:
    """Write events, frames, observations and a manifest atomically.

    The directory is first created under a temporary name and renamed only
    after every file and checksum is written.
    """
    if not _SAFE_ID.fullmatch(data.recording_id):
        raise ValueError("recording_id contains unsupported characters")
    root_path = Path(root)
    root_path.mkdir(parents=True, exist_ok=True)
    final = root_path / data.recording_id
    if final.exists():
        raise FileExistsError(f"recording already exists: {final}")
    temp = root_path / f".{data.recording_id}.tmp-{uuid.uuid4().hex[:8]}"
    temp.mkdir()
    try:
        frames_dir = temp / "frames"
        frames_dir.mkdir()
        frame_paths: dict[str, str] = {}
        frame_rows: list[dict[str, object]] = []
        for frame in data.frames:
            relative = f"frames/{frame.id}.png"
            target = temp / relative
            target.write_bytes(frame.png)
            frame_paths[frame.id] = relative
            frame_rows.append(
                {
                    "id": frame.id,
                    "path": relative,
                    "timestamp_ns": frame.timestamp_ns,
                    "wall_time_ns": frame.wall_time_ns,
                    "width": frame.width,
                    "height": frame.height,
                    "bytes": len(frame.png),
                    "sha256": hashlib.sha256(frame.png).hexdigest(),
                }
            )

        events_path = temp / "events.jsonl"
        events_path.write_bytes(_jsonl([event.to_dict() for event in data.events]))
        frames_path = temp / "frames.jsonl"
        frames_path.write_bytes(_jsonl(frame_rows))
        observation_rows: list[dict[str, object]] = []
        for observation in data.observations:
            observation_rows.append(
                {
                    "id": observation.id,
                    "event_sequence": observation.event_sequence,
                    "kind": observation.kind,
                    "timestamp_ns": observation.timestamp_ns,
                    "wall_time_ns": observation.wall_time_ns,
                    "display_id": observation.display_id,
                    "x": observation.x,
                    "y": observation.y,
                    "before_frame_id": observation.before_frame,
                    "after_frame_id": observation.after_frame,
                    "before_frame": (
                        frame_paths.get(observation.before_frame)
                        if observation.before_frame
                        else None
                    ),
                    "after_frame": (
                        frame_paths.get(observation.after_frame)
                        if observation.after_frame
                        else None
                    ),
                }
            )
        observations_path = temp / "observations.jsonl"
        observations_path.write_bytes(_jsonl(observation_rows))

        files = {
            "events": _file_info(temp, events_path, "events.jsonl"),
            "frames": _file_info(temp, frames_path, "frames.jsonl"),
            "observations": _file_info(temp, observations_path, "observations.jsonl"),
        }
        manifest: dict[str, object] = {
            "format": RECORDING_FORMAT,
            "version": RECORDING_FORMAT_VERSION,
            "recording_id": data.recording_id,
            "title": data.title,
            "workspace_id": data.workspace_id,
            "created_by": data.created_by,
            "created_at_utc": _utc(time.time_ns()),
            "started_at_utc": _utc(data.started_wall_ns),
            "ended_at_utc": _utc(data.ended_wall_ns),
            "started_monotonic_ns": data.started_at_ns,
            "ended_monotonic_ns": data.ended_at_ns,
            "duration_ms": round(data.duration_ns / 1_000_000, 3),
            "display": data.display.to_dict(),
            "displays": [display.to_dict() for display in data.displays],
            "frame_interval_ms": round(data.frame_interval_ns / 1_000_000, 3),
            "after_delay_ms": round(data.after_delay_ns / 1_000_000, 3),
            "counts": {
                "events": len(data.events),
                "frames": len(data.frames),
                "observations": len(data.observations),
            },
            "files": files,
            "checksum_algorithm": "sha256",
        }
        manifest_path = temp / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temp.rename(final)
    except Exception:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    return RecordingArtifacts(
        recording_id=data.recording_id,
        directory=final,
        manifest=manifest,
    )
