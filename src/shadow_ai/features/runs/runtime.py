"""Runtime used by a v2 run process while it drives the legacy AgentR2."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

from .safety import ActionInfo, action_info, assess_action
from .store import RunStore


class RunAborted(BaseException):
    """Deliberately BaseException: AgentR2 catches Exception and would hide it."""

    def __init__(self, status: str, message: str = "") -> None:
        super().__init__(message or status)
        self.status = status
        self.message = message


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _duration_ms(started_at: str | None, ended_at: datetime) -> int | None:
    if not started_at:
        return None
    try:
        return int((ended_at - datetime.fromisoformat(started_at)).total_seconds() * 1000)
    except (TypeError, ValueError):
        return None


class RunRuntime:
    def __init__(self, store: RunStore, run_id: str, *, confirmation_timeout: float = 120.0) -> None:
        self.store = store
        self.run_id = run_id
        record = store.get_any(run_id)
        if record is None:
            raise RuntimeError("Run not found")
        self.record = record
        self.run_dir = store.dir(run_id)
        self.confirmation_timeout = max(10.0, float(confirmation_timeout))
        self.started_monotonic = time.monotonic()
        timeout = self.record.get("timeout_seconds")
        self.deadline = (
            None if timeout is None else self.started_monotonic + max(10, int(timeout))
        )
        self._finished = False

    # --------------------------------------------------------------- lifecycle
    def save(self) -> None:
        self.store.save(self.record)

    def start(self) -> None:
        self.record["pid"] = os.getpid()
        self.record["started_at"] = _now()
        self.record["status"] = "running"
        self.started_monotonic = time.monotonic()
        timeout = self.record.get("timeout_seconds")
        self.deadline = (
            None if timeout is None else self.started_monotonic + max(10, int(timeout))
        )
        self.save()

    def checkpoint(self) -> None:
        if self.store.stop_path(self.run_id).exists():
            raise RunAborted("stopped", "Остановлено пользователем")
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise RunAborted("timeout", "Превышен таймаут прогона")

    def finish(self, status: str, error: str = "") -> None:
        if self._finished:
            return
        self._finished = True
        now = datetime.now(timezone.utc)
        self.record["status"] = status
        self.record["error"] = (error or "")[:1000]
        self.record["finished_at"] = now.isoformat()
        self.record["duration_ms"] = _duration_ms(self.record.get("started_at"), now)
        self.save()

    def add_usage(self, usage: dict | None) -> None:
        if not isinstance(usage, dict):
            return
        try:
            self.record["tokens_in"] = int(self.record.get("tokens_in") or 0) + int(
                usage.get("prompt_tokens") or usage.get("input_tokens") or 0
            )
            self.record["tokens_out"] = int(self.record.get("tokens_out") or 0) + int(
                usage.get("completion_tokens") or usage.get("output_tokens") or 0
            )
        except (TypeError, ValueError):
            pass

    # ---------------------------------------------------------------- evidence
    def _evidence(self, source: str | os.PathLike | None, step_id: str, suffix: str) -> str:
        if not source:
            return ""
        try:
            path = Path(source)
            if not path.is_file():
                return ""
            target_dir = self.run_dir / "evidence"
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / f"{step_id}-{suffix}{path.suffix or '.png'}"
            shutil.copyfile(path, target)
            return f"evidence/{target.name}"
        except OSError:
            return ""

    @staticmethod
    def _digest(path: Path) -> str | None:
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return None

    # ----------------------------------------------------------------- actions
    def begin_action(self, action, before_image: str | os.PathLike | None) -> dict:
        """Gate one proposed action and append its run step."""
        self.checkpoint()
        info: ActionInfo = action_info(action)
        decision = assess_action(action)
        index = len(self.record.get("steps") or []) + 1
        step_id = f"s{index:04d}"
        step = {
            "id": step_id,
            "index": index,
            "created_at": _now(),
            "action_type": info.type,
            "action": info.args,
            "summary": info.summary,
            "risk_rule": decision.rule,
            "decision": "allowed",
            "status": "proposed",
            "outcome": "",
            "before": "",
            "after": "",
            "screen_changed": None,
        }
        self.record.setdefault("steps", []).append(step)
        step["before"] = self._evidence(before_image, step_id, "before")
        if decision.requires_confirmation:
            step["risk_reason"] = decision.reason
            # Confirmation is intentionally disabled: v2 runs carry out the
            # model's actions immediately. Stop remains the user's control.
            step["decision"] = "allowed"
        step["status"] = "executing"
        self.save()
        return step

    def _ask_confirmation(self, step: dict, info: ActionInfo, reason: str, rule: str) -> bool:
        request_id = "cf-" + secrets.token_hex(6)
        created = datetime.now(timezone.utc)
        expires = created.timestamp() + self.confirmation_timeout
        request = {
            "id": request_id,
            "step_id": step.get("id"),
            "step_index": step.get("index"),
            "created_at": created.isoformat(),
            "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
            "action_type": info.type,
            "action": info.args,
            "summary": info.summary,
            "reason": reason,
            "rule": rule,
            "status": "pending",
        }
        self.record.setdefault("confirmations", []).append(request)
        step["confirmation_id"] = request_id
        self.record["status"] = "awaiting_confirmation"
        self.save()
        while True:
            if self.store.stop_path(self.run_id).exists():
                request["status"] = "cancelled"
                step["status"] = "stopped"
                self.save()
                raise RunAborted("stopped", "Остановлено пользователем")
            if time.monotonic() > self.deadline:
                request["status"] = "expired"
                step["status"] = "timeout"
                self.save()
                raise RunAborted("timeout", "Превышен таймаут прогона")
            if time.time() > expires:
                request["status"] = "expired"
                step["status"] = "denied"
                self.save()
                return False
            decision = self.store.read_decision(self.run_id, request_id)
            if decision is not None:
                if bool(decision.get("approved")):
                    request["status"] = "approved"
                    request["decided_by"] = decision.get("by", "")
                    request["decided_at"] = decision.get("at", "")
                    self.record["status"] = "running"
                    self.save()
                    return True
                request["status"] = "denied"
                request["decided_by"] = decision.get("by", "")
                request["decided_at"] = decision.get("at", "")
                step["status"] = "denied"
                self.save()
                return False
            time.sleep(0.25)

    def mark_executed(self, step: dict) -> None:
        step["status"] = "executed"
        self.save()

    def mark_step_error(self, step: dict, error: BaseException) -> None:
        step["status"] = "failed"
        step["error"] = f"{type(error).__name__}: {error}"[:800]
        self.save()

    def complete_step(
        self,
        step: dict,
        outcome: str,
        after_image: str | os.PathLike | None,
    ) -> None:
        step["outcome"] = (outcome or "")[:2000]
        step["after"] = self._evidence(after_image, step["id"], "after")
        before = self.run_dir / step.get("before", "") if step.get("before") else None
        after = self.run_dir / step.get("after", "") if step.get("after") else None
        if before and after and before.is_file() and after.is_file():
            step["screen_changed"] = self._digest(before) != self._digest(after)
        step["status"] = "done"
        self.record["status"] = "running"
        self.save()
