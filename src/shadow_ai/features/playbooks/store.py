"""File-backed structured playbooks with immutable numbered versions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

from .source import PlaybookError

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def content_hash(content: dict) -> str:
    canonical = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PlaybookStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, playbook_id: str) -> Path:
        if not _SAFE_ID.fullmatch(playbook_id):
            raise PlaybookError("Некорректный идентификатор регламента")
        return self.root / f"{playbook_id}.json"

    def _read(self, playbook_id: str) -> dict:
        path = self._path(playbook_id)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise PlaybookError("Регламент не найден") from None
        except (OSError, json.JSONDecodeError):
            raise PlaybookError("Файл регламента повреждён") from None
        if not isinstance(record, dict) or record.get("id") != playbook_id:
            raise PlaybookError("Файл регламента повреждён")
        return record

    def _write(self, record: dict) -> None:
        path = self._path(record["id"])
        self.root.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp, path)

    @staticmethod
    def _latest(record: dict) -> dict | None:
        versions = record.get("versions") or []
        return max(versions, key=lambda item: int(item.get("version") or 0)) if versions else None

    def _summary(self, record: dict) -> dict:
        latest = self._latest(record)
        return {
            "id": record.get("id"),
            "workspace_id": record.get("workspace_id"),
            "title": record.get("title"),
            "description": record.get("description", ""),
            "status": record.get("status"),
            "source_recording_id": record.get("source_recording_id"),
            "created_by": record.get("created_by"),
            "created_at": record.get("created_at"),
            "updated_at": record.get("updated_at"),
            "versions": len(record.get("versions") or []),
            "latest_version": latest.get("version") if latest else None,
            "latest_version_id": latest.get("id") if latest else None,
            "step_count": len(latest.get("steps") or []) if latest else 0,
            "goal": latest.get("goal", "") if latest else "",
            "parameters": len(latest.get("parameters") or []) if latest else 0,
            "review": latest.get("review") if latest else None,
        }

    def list(self, workspace_id: str) -> list[dict]:
        with self._lock:
            result = []
            for path in self.root.glob("*.json"):
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(record, dict) and record.get("workspace_id") == workspace_id:
                    result.append(self._summary(record))
            result.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
            return result

    def get(self, workspace_id: str, playbook_id: str) -> dict | None:
        with self._lock:
            try:
                record = self._read(playbook_id)
            except PlaybookError:
                return None
            if record.get("workspace_id") != workspace_id:
                return None
            latest = self._latest(record)
            return {**record, "latest": latest}

    def create(
        self,
        workspace_id: str,
        title: str,
        description: str,
        created_by: str,
        source_recording_id: str,
    ) -> dict:
        with self._lock:
            playbook_id = "pb-" + secrets.token_hex(8)
            now = _now()
            record = {
                "id": playbook_id,
                "workspace_id": workspace_id,
                "title": (title or "Регламент")[:200],
                "description": (description or "")[:1000],
                "status": "draft",
                "source_recording_id": source_recording_id,
                "created_by": created_by,
                "created_at": now,
                "updated_at": now,
                "versions": [],
            }
            self._write(record)
            return record

    def save(self, record: dict) -> None:
        with self._lock:
            self._write(record)

    def add_version(
        self,
        record: dict,
        content: dict,
        *,
        note: str = "",
        created_by: str = "",
        source_recording_id: str = "",
        review: dict | None = None,
    ) -> tuple[dict, dict, bool]:
        """Add a version unless the canonical content equals the previous one."""
        with self._lock:
            digest = content_hash(content)
            latest = self._latest(record)
            if latest is not None and latest.get("hash") == digest:
                return record, latest, False
            version_number = 1 + max(
                [int(item.get("version") or 0) for item in (record.get("versions") or [])] or [0]
            )
            now = _now()
            version = {
                "id": "pv-" + secrets.token_hex(8),
                "version": version_number,
                "created_at": now,
                "created_by": created_by,
                "note": (note or "")[:500],
                "source_recording_id": source_recording_id,
                "goal": content.get("goal", ""),
                "steps": content.get("steps") or [],
                "parameters": content.get("parameters") or [],
                "defaults": content.get("defaults") or {},
                "review": review if review is not None else content.get("review"),
                "hash": digest,
            }
            record.setdefault("versions", []).append(version)
            record["updated_at"] = now
            self._write(record)
            return record, version, True

    def set_status(self, workspace_id: str, playbook_id: str, status: str) -> dict | None:
        if status not in ("draft", "published", "archived"):
            raise PlaybookError("Неизвестный статус регламента")
        with self._lock:
            record = self.get(workspace_id, playbook_id)
            if record is None:
                return None
            record.pop("latest", None)
            record["status"] = status
            record["updated_at"] = _now()
            self._write(record)
            return self.get(workspace_id, playbook_id)
