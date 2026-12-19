"""Interactive step-by-step teaching sessions for the unified Agent tab.

A session is intentionally a small, explicit memory: the user confirms which
completed Live turns are steps of the future playbook. The accepted steps are
also passed back to the next Live turn, so the model sees what has already
been done.
"""

from __future__ import annotations

import copy
import json
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class TeachingError(RuntimeError):
    """A user-readable error in the teaching-session flow."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _short(value: Any, limit: int = 2000) -> str:
    return str(value or "").strip()[:limit]


class TeachingService:
    def __init__(self, data_root: Path | str) -> None:
        self.data_root = Path(data_root)
        self.path = self.data_root / "live" / "teaching.json"
        self._lock = threading.RLock()
        self._workspaces: dict[str, dict[str, Any]] = {}
        self._load_locked()

    # --------------------------------------------------------------- persistence
    def _load_locked(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except Exception:  # noqa: BLE001
            raw = {}
        workspaces = raw.get("workspaces") if isinstance(raw, dict) else None
        if not isinstance(workspaces, dict):
            workspaces = {}
        cleaned: dict[str, dict[str, Any]] = {}
        for workspace_id, session in workspaces.items():
            if not isinstance(workspace_id, str) or not isinstance(session, dict):
                continue
            steps = session.get("steps") if isinstance(session.get("steps"), list) else []
            pending = session.get("pending") if isinstance(session.get("pending"), dict) else None
            cleaned[workspace_id] = {
                "id": str(session.get("id") or ("teach-" + secrets.token_hex(8))),
                "goal": _short(session.get("goal"), 1000),
                "created_at": str(session.get("created_at") or _now()),
                "updated_at": str(session.get("updated_at") or _now()),
                "steps": copy.deepcopy(steps),
                "pending": copy.deepcopy(pending) if pending else None,
            }
        self._workspaces = cleaned

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"workspaces": self._workspaces}, ensure_ascii=False, indent=2
        ) + "\n"
        temp = self.path.with_name(self.path.name + "." + secrets.token_hex(4) + ".tmp")
        try:
            temp.write_text(payload, encoding="utf-8")
            os.replace(temp, self.path)
        except Exception as error:  # noqa: BLE001
            try:
                temp.unlink()
            except OSError:
                pass
            raise TeachingError("Не удалось сохранить учебную сессию") from error

    def _new_session(self, goal: str = "") -> dict[str, Any]:
        now = _now()
        return {
            "id": "teach-" + secrets.token_hex(8),
            "goal": _short(goal, 1000),
            "created_at": now,
            "updated_at": now,
            "steps": [],
            "pending": None,
        }

    def _ensure_locked(self, workspace_id: str) -> dict[str, Any]:
        key = str(workspace_id)
        session = self._workspaces.get(key)
        if session is None:
            session = self._new_session()
            self._workspaces[key] = session
        return session

    # --------------------------------------------------------------------- reads
    def get(self, workspace_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._ensure_locked(workspace_id)
            return copy.deepcopy(session)

    # ----------------------------------------------------------------- mutations
    def start(self, workspace_id: str, goal: str = "") -> dict[str, Any]:
        with self._lock:
            session = self._new_session(goal)
            self._workspaces[str(workspace_id)] = session
            self._save_locked()
            return copy.deepcopy(session)

    def set_pending(self, workspace_id: str, execution_id: str, instruction: str) -> dict[str, Any]:
        with self._lock:
            session = self._ensure_locked(workspace_id)
            if session.get("pending"):
                raise TeachingError("Сначала примите или исправьте предыдущий шаг")
            session["pending"] = {
                "execution_id": str(execution_id),
                "instruction": _short(instruction, 2000),
                "started_at": _now(),
            }
            session["updated_at"] = _now()
            self._save_locked()
            return copy.deepcopy(session)

    def accept(self, workspace_id: str, execution_id: str, execution: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(execution, dict):
            raise TeachingError("Прогон шага не найден")
        if execution.get("status") != "done":
            raise TeachingError("Принять можно только успешно завершённый шаг")
        with self._lock:
            session = self._ensure_locked(workspace_id)
            if any(step.get("execution_id") == execution_id for step in session["steps"]):
                return copy.deepcopy(session)
            pending = session.get("pending")
            if not pending or pending.get("execution_id") != execution_id:
                raise TeachingError("Этот прогон не является текущим шагом обучения")
            instruction = _short(pending.get("instruction"), 2000)
            if not instruction:
                raise TeachingError("В шаге нет инструкции")
            summary = _short(execution.get("summary"), 1200)
            session["steps"].append({
                "id": "ts-" + secrets.token_hex(6),
                "instruction": instruction,
                "title": instruction[:160],
                "expected": summary or "Шаг выполнен",
                "execution_id": execution_id,
                "accepted_at": _now(),
                "action_count": int(execution.get("step_count") or 0),
            })
            session["pending"] = None
            session["updated_at"] = _now()
            self._save_locked()
            return copy.deepcopy(session)

    def dismiss(self, workspace_id: str, execution_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            session = self._ensure_locked(workspace_id)
            pending = session.get("pending")
            if pending and (execution_id is None or pending.get("execution_id") == execution_id):
                session["pending"] = None
                session["updated_at"] = _now()
                self._save_locked()
            return copy.deepcopy(session)

    def remove_step(self, workspace_id: str, step_id: str) -> dict[str, Any]:
        with self._lock:
            session = self._ensure_locked(workspace_id)
            before = len(session["steps"])
            session["steps"] = [step for step in session["steps"] if step.get("id") != step_id]
            if len(session["steps"]) != before:
                session["updated_at"] = _now()
                self._save_locked()
            return copy.deepcopy(session)

    # -------------------------------------------------------------------- memory
    def prompt_for(self, workspace_id: str, text: str) -> str:
        """Give Live the accepted teaching steps as compact session memory."""
        with self._lock:
            steps = copy.deepcopy(self._ensure_locked(workspace_id).get("steps") or [])
        if not steps:
            return text
        lines = [
            "Ты выполняешь регламент пошагово. Уже подтверждённые шаги пользователя:",
        ]
        for index, step in enumerate(steps[-30:], start=1):
            lines.append(f"{index}. {_short(step.get('instruction'), 900)}")
        lines.extend([
            "",
            f"Текущий шаг, который нужно выполнить сейчас: {text}",
            "Выполни только этот текущий шаг, не повторяй уже выполненные шаги и не забегай вперёд. "
            "После выполнения вызови finish с кратким итогом именно этого шага.",
        ])
        return "\n".join(lines)[:12000]

    def playbook_content(self, workspace_id: str, goal: str = "") -> dict[str, Any]:
        with self._lock:
            session = copy.deepcopy(self._ensure_locked(workspace_id))
        steps = session.get("steps") or []
        if not steps:
            raise TeachingError("Сначала примите хотя бы один выполненный шаг")
        content_steps = []
        for index, step in enumerate(steps, start=1):
            instruction = _short(step.get("instruction"), 2000)
            content_steps.append({
                "id": f"step-{index}",
                "title": instruction[:160],
                "instruction": instruction,
                "expected": _short(step.get("expected")) or "Шаг выполнен",
                "actions": [],
                "source": {
                    "origin": "live_teaching",
                    "step_id": step.get("id"),
                    "execution_id": step.get("execution_id"),
                },
            })
        return {
            "goal": _short(goal, 2000) or _short(session.get("goal"), 2000)
            or "Выполнить шаги, записанные в режиме обучения.",
            "steps": content_steps,
            "parameters": [],
            "defaults": {},
        }

    def clear(self, workspace_id: str) -> dict[str, Any]:
        return self.start(workspace_id, "")
