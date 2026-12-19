"""File-backed run records and their local stop/confirmation controls."""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
ACTIVE_STATUSES = ("starting", "running", "awaiting_confirmation", "stopping")


class RunError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RunStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def dir(self, run_id: str) -> Path:
        if not _SAFE_ID.fullmatch(run_id):
            raise RunError("Некорректный идентификатор прогона")
        return self.root / run_id

    def create(
        self,
        workspace_id: str,
        playbook_id: str,
        version_id: str,
        *,
        title: str,
        goal: str,
        params: dict,
        max_steps: int | None,
        timeout_seconds: int | None,
        created_by: str,
        version_number: int | None = None,
    ) -> dict:
        with self._lock:
            run_id = "run2-" + secrets.token_hex(8)
            directory = self.dir(run_id)
            directory.mkdir(parents=True, exist_ok=False)
            now = _now()
            record = {
                "id": run_id,
                "workspace_id": workspace_id,
                "playbook_id": playbook_id,
                "version_id": version_id,
                "version_number": version_number,
                "title": title,
                "goal": goal,
                "params": params,
                "max_steps": max_steps,
                "timeout_seconds": timeout_seconds,
                "created_by": created_by,
                "created_at": now,
                "started_at": None,
                "finished_at": None,
                "duration_ms": None,
                "status": "starting",
                "error": "",
                "pid": None,
                "steps": [],
                "confirmations": [],
                "tokens_in": 0,
                "tokens_out": 0,
            }
            self._write_record(record)
            return record

    def _record_path(self, run_id: str) -> Path:
        return self.dir(run_id) / "run.json"

    def _write_record(self, record: dict) -> None:
        directory = self.dir(record["id"])
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "run.json"
        temp = directory / "run.json.tmp"
        temp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)

    def save(self, record: dict) -> None:
        with self._lock:
            self._write_record(record)

    def get_any(self, run_id: str) -> dict | None:
        with self._lock:
            try:
                return json.loads(self._record_path(run_id).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, RunError):
                return None

    def get(self, workspace_id: str, run_id: str) -> dict | None:
        record = self.get_any(run_id)
        if record is None or record.get("workspace_id") != workspace_id:
            return None
        return record

    def list(self, workspace_id: str) -> list[dict]:
        with self._lock:
            records = []
            for directory in self.root.iterdir():
                if not directory.is_dir():
                    continue
                try:
                    record = json.loads((directory / "run.json").read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(record, dict) and record.get("workspace_id") == workspace_id:
                    records.append(self._summary(record))
            records.sort(key=lambda item: item.get("created_at") or "", reverse=True)
            return records

    @staticmethod
    def _summary(record: dict) -> dict:
        return {
            "id": record.get("id"),
            "workspace_id": record.get("workspace_id"),
            "playbook_id": record.get("playbook_id"),
            "version_id": record.get("version_id"),
            "title": record.get("title"),
            "goal": record.get("goal"),
            "status": record.get("status"),
            "created_by": record.get("created_by"),
            "created_at": record.get("created_at"),
            "started_at": record.get("started_at"),
            "finished_at": record.get("finished_at"),
            "duration_ms": record.get("duration_ms"),
            "steps_count": len(record.get("steps") or []),
            "pending_confirmations": sum(
                1 for item in (record.get("confirmations") or [])
                if item.get("status") == "pending"
            ),
            "error": record.get("error") or "",
        }

    # ------------------------------------------------------------- controls
    def stop_path(self, run_id: str) -> Path:
        return self.dir(run_id) / "stop.json"

    def request_stop(self, run_id: str, requested_by: str = "") -> bool:
        record = self.get_any(run_id)
        if record is None:
            return False
        if record.get("status") not in ACTIVE_STATUSES:
            return False
        path = self.stop_path(run_id)
        try:
            with self._lock:
                temp = path.with_suffix(".tmp")
                temp.write_text(json.dumps({"requested_at": _now(), "requested_by": requested_by}), encoding="utf-8")
                os.replace(temp, path)
        except OSError:
            return False
        return True

    def decision_path(self, run_id: str, request_id: str) -> Path:
        if not _SAFE_ID.fullmatch(request_id) or not request_id.startswith("cf-"):
            raise RunError("Некорректный идентификатор подтверждения")
        return self.dir(run_id) / f"confirm-{request_id}.json"

    def write_decision(self, run_id: str, request_id: str, approved: bool, by: str) -> None:
        path = self.decision_path(run_id, request_id)
        temp = path.with_suffix(".tmp")
        temp.write_text(
            json.dumps({"approved": bool(approved), "by": by, "at": _now()}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temp, path)

    def read_decision(self, run_id: str, request_id: str) -> dict | None:
        try:
            return json.loads(self.decision_path(run_id, request_id).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, RunError):
            return None
