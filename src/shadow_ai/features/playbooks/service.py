"""Application service for structured playbooks: generation, versions, rendering."""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

from .generate import PlaybookGenerator
from .params import parameter_schema, render_content
from .source import PlaybookError, build_gestures, load_recording
from .store import PlaybookStore


def normalize_content(content: dict) -> dict:
    if not isinstance(content, dict):
        raise PlaybookError("Содержимое регламента должно быть объектом")
    steps = content.get("steps")
    if not isinstance(steps, list) or not steps:
        raise PlaybookError("В регламенте должен быть хотя бы один шаг")
    normalized_steps = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise PlaybookError(f"Шаг {index + 1} имеет неверный формат")
        title = str(step.get("title") or "").strip()
        instruction = str(step.get("instruction") or "").strip()
        if not title and not instruction:
            raise PlaybookError(f"Шаг {index + 1} должен содержать название или инструкцию")
        normalized = {
            "id": str(step.get("id") or f"step-{index + 1}"),
            "title": title or instruction[:160],
            "instruction": instruction or title,
            "expected": str(step.get("expected") or "").strip(),
            "actions": step.get("actions") if isinstance(step.get("actions"), list) else [],
            "source": step.get("source") if isinstance(step.get("source"), dict) else {},
        }
        normalized_steps.append(normalized)
    parameters = content.get("parameters") if isinstance(content.get("parameters"), list) else []
    defaults = content.get("defaults") if isinstance(content.get("defaults"), dict) else {}
    base = {
        "goal": str(content.get("goal") or "").strip(),
        "steps": normalized_steps,
        "parameters": parameters,
        "defaults": defaults,
    }
    base["parameters"] = parameter_schema(base)
    return base


class PlaybookService:
    def __init__(self, data_root: Path | str, recordings_dir: Path | str, providers) -> None:
        self.data_root = Path(data_root)
        self.recordings_dir = Path(recordings_dir)
        self.providers = providers
        self.store = PlaybookStore(self.data_root / "playbooks")

    def list(self, workspace_id: str) -> list[dict]:
        return self.store.list(workspace_id)

    def get(self, workspace_id: str, playbook_id: str) -> dict | None:
        return self.store.get(workspace_id, playbook_id)

    def generate_from_recording(
        self,
        recording_id: str,
        workspace_id: str,
        created_by: str,
        *,
        title: str = "",
    ) -> dict:
        recording = load_recording(self.recordings_dir, recording_id, workspace_id)
        gestures = build_gestures(recording)
        if not gestures:
            raise PlaybookError("В записи нет действий для регламента")
        manifest = recording["manifest"]
        title = title.strip()[:200] or str(manifest.get("title") or "Регламент из записи")[:200]
        content, review = PlaybookGenerator(self.providers).generate(
            recording, gestures, title=title
        )
        content = normalize_content(content)
        record = self.store.create(
            workspace_id,
            title,
            f"структурированный регламент из точной записи {recording_id}",
            created_by,
            recording_id,
        )
        self.store.add_version(
            record,
            content,
            note="Сгенерировано из точной записи",
            created_by=created_by,
            source_recording_id=recording_id,
            review=review,
        )
        return self.get(workspace_id, record["id"])

    def add_version(
        self,
        workspace_id: str,
        playbook_id: str,
        content: dict,
        *,
        note: str = "",
        created_by: str = "",
    ) -> dict:
        record = self.store.get(workspace_id, playbook_id)
        if record is None:
            raise PlaybookError("Регламент не найден")
        if record.get("status") == "archived":
            raise PlaybookError("Регламент в архиве")
        record.pop("latest", None)
        normalized = normalize_content(content)
        self.store.add_version(
            record,
            normalized,
            note=note,
            created_by=created_by,
            source_recording_id=record.get("source_recording_id", ""),
        )
        return self.get(workspace_id, playbook_id)

    def create_from_steps(
        self,
        workspace_id: str,
        title: str,
        goal: str,
        steps: list[dict],
        created_by: str = "",
    ) -> dict:
        """Compile accepted interactive teaching steps into a normal v2 playbook."""
        content = normalize_content({
            "goal": goal,
            "steps": steps,
            "parameters": [],
            "defaults": {},
        })
        record = self.store.create(
            workspace_id,
            (title or "Регламент из обучения")[:200],
            "Собрано из пошагового обучения в Live",
            created_by,
            "",
        )
        self.store.add_version(
            record,
            content,
            note="Собрано из пошагового обучения",
            created_by=created_by,
        )
        return self.get(workspace_id, record["id"])

    def set_status(self, workspace_id: str, playbook_id: str, status: str) -> dict:
        record = self.store.set_status(workspace_id, playbook_id, status)
        if record is None:
            raise PlaybookError("Регламент не найден")
        return record

    @staticmethod
    def _version(record: dict, version_id: str | None = None) -> dict:
        versions = record.get("versions") or []
        if version_id:
            version = next((item for item in versions if item.get("id") == version_id), None)
        else:
            version = max(versions, key=lambda item: int(item.get("version") or 0)) if versions else None
        if version is None:
            raise PlaybookError("Версия регламента не найдена")
        return version

    def render(
        self,
        workspace_id: str,
        playbook_id: str,
        version_id: str | None = None,
        values: dict[str, str] | None = None,
    ) -> dict:
        record = self.store.get(workspace_id, playbook_id)
        if record is None:
            raise PlaybookError("Регламент не найден")
        version = self._version(record, version_id)
        merged = {str(item.get("name")): str(item.get("default") or "") for item in (version.get("parameters") or [])}
        merged.update({str(key): str(value) for key, value in (values or {}).items()})
        return render_content(version, merged)

    @staticmethod
    def _text(version: dict) -> str:
        lines = [f"Цель: {version.get('goal', '')}"]
        for index, step in enumerate(version.get("steps") or [], start=1):
            lines.append(f"{index}. {step.get('title', '')}")
            lines.append(f"   {step.get('instruction', '')}")
            if step.get("expected"):
                lines.append(f"   Проверка: {step.get('expected')}")
        return "\n".join(lines)

    def diff_versions(
        self, workspace_id: str, playbook_id: str, from_id: str, to_id: str
    ) -> str:
        record = self.store.get(workspace_id, playbook_id)
        if record is None:
            raise PlaybookError("Регламент не найден")
        left = self._version(record, from_id)
        right = self._version(record, to_id)
        return "\n".join(
            difflib.unified_diff(
                self._text(left).splitlines(),
                self._text(right).splitlines(),
                fromfile=f"v{left.get('version')}",
                tofile=f"v{right.get('version')}",
                lineterm="",
            )
        )
