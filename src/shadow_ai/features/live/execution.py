"""Background execution of real Live turns with persisted step results.

This layer owns the bridge between the Live turn-loop, the FakeAgent state
machine and the trusted local confirmation dialog.  It never exposes a web
approval endpoint: the web UI can only observe and Stop.
"""

from __future__ import annotations

import copy
import json
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .actions import LiveAction
from .engine import LiveEngine, normalize_monitor

_ACTIVE_STATUSES = frozenset({"queued", "running"})
_FINAL_STATUSES = frozenset({"done", "failed", "stopped", "cancelled"})
_MAX_HISTORY = 20
_MAX_TEXT_LENGTH = 2000
_RESTART_ERROR = "Сервер был перезапущен"


class LiveExecutionError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _short(value: Any, limit: int = 800) -> str:
    text = value if isinstance(value, str) else str(value or "")
    return text[:limit]


class _AgentGate:
    """Adapts the FakeAgent state machine to the engine ControlGate protocol.

    Confirmation is intentionally disabled: the user asked for Live actions to
    run immediately. Pause, Stop and the dispatch checks remain in force.
    """

    def __init__(self, agent: Any):
        self._agent = agent

    def _snapshot(self) -> Any:
        try:
            return self._agent.snapshot()
        except Exception:
            return None

    def _state(self) -> str:
        snap = self._snapshot()
        try:
            return snap.state.value
        except Exception:
            return "stopped"

    def wait_until_runnable(self) -> bool:
        while True:
            state = self._state()
            if state == "live":
                return True
            if state in ("idle", "stopped", "recording", "running"):
                return False
            # paused/reviewing: wait until a local action clears it or Stop.
            time.sleep(0.05)

    def before_dispatch(self) -> bool:
        return self._state() == "live"

    def sleep_ms(self, ms: int) -> bool:
        deadline = time.monotonic() + (max(0, int(ms)) / 1000.0)
        while True:
            if not self.wait_until_runnable():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(0.05, remaining))

    def confirm(self, action: LiveAction, observation: Any) -> bool:
        return True


class _CaptureTracker:
    """Wraps capture so the Windows executor can resolve the same monitor."""

    def __init__(self, capture_fn: Callable[..., Any]):
        self._capture_fn = capture_fn
        self._lock = threading.Lock()
        self._monitor: dict[str, Any] = {}

    def __call__(self, monitor_id: str | None) -> Any:
        result = self._capture_fn(monitor_id)
        try:
            monitor = normalize_monitor(result)
            with self._lock:
                self._monitor = monitor
        except Exception:
            pass
        return result

    def monitor(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._monitor)


class LiveExecutionService:
    """Persisted, thread-safe queue of real Live turns (one per workspace)."""

    def __init__(
        self,
        data_root: Path | str,
        providers: Any,
        agent_lookup: Callable[[str], Any],
        *,
        executor_factory: Callable[[Callable[[], dict[str, Any]]], Any] | None = None,
        capture_fn: Callable[..., Any] | None = None,
        planner: Any | None = None,
        grounder: Any | None = None,
        start_thread: bool = True,
    ) -> None:
        self.data_root = Path(data_root)
        self.executions_path = self.data_root / "live" / "executions.json"
        self._providers = providers
        self._agent_lookup = agent_lookup
        self._executor_factory = executor_factory
        self._capture_fn = capture_fn
        self._planner = planner
        self._grounder = grounder
        self._start_thread = bool(start_thread)
        self._lock = threading.RLock()
        self._records: list[dict[str, Any]] = []
        with self._lock:
            self._load_locked()

    # ------------------------------------------------------------------ persistence
    def _load_locked(self) -> None:
        try:
            raw = self.executions_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._records = []
            return
        except Exception:
            self._records = []
            return
        try:
            data = json.loads(raw)
        except Exception:
            data = None
        if not isinstance(data, list):
            self._records = []
            return
        records: list[dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            if not isinstance(item.get("id"), str) or not isinstance(item.get("workspace_id"), str):
                continue
            record = copy.deepcopy(item)
            record.setdefault("text", "")
            record.setdefault("status", "failed")
            record.setdefault("created_at", _now())
            record.setdefault("started_at", None)
            record.setdefault("finished_at", None)
            record.setdefault("created_by", "")
            record.setdefault("monitor_id", None)
            record.setdefault("summary", "")
            record.setdefault("error", "")
            record.setdefault("prompt", "")
            record.setdefault("steps", [])
            record.setdefault("step_count", len(record.get("steps") or []))
            record.setdefault("elapsed_ms", 0)
            records.append(record)
        self._records = records
        changed = False
        for record in self._records:
            if record.get("status") in _ACTIVE_STATUSES:
                record["status"] = "failed"
                record["error"] = _RESTART_ERROR
                record["finished_at"] = _now()
                changed = True
        if changed:
            try:
                self._save_locked()
            except Exception:
                pass

    def _save_locked(self) -> None:
        self.executions_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._records, ensure_ascii=True, indent=2) + "\n"
        temp = self.executions_path.with_name(
            f"{self.executions_path.name}.{secrets.token_hex(4)}.tmp"
        )
        try:
            with open(temp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
            os.replace(temp, self.executions_path)
        except Exception:
            try:
                temp.unlink()
            except OSError:
                pass
            raise

    def _find_locked(self, request_id: str) -> dict[str, Any] | None:
        for record in self._records:
            if record.get("id") == request_id:
                return record
        return None

    def _trim_locked(self, workspace_id: str) -> None:
        indexes = [i for i, r in enumerate(self._records) if r.get("workspace_id") == workspace_id]
        if len(indexes) <= _MAX_HISTORY:
            return
        drop = set(indexes[:-_MAX_HISTORY])
        self._records = [r for i, r in enumerate(self._records) if i not in drop]

    # ------------------------------------------------------------------ public API
    def list(self, workspace_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [
                copy.deepcopy(record)
                for record in self._records
                if record.get("workspace_id") == workspace_id
            ][-_MAX_HISTORY:]

    def _validate(self, text: Any) -> str:
        if not isinstance(text, str):
            raise LiveExecutionError("Текст запроса должен быть строкой")
        cleaned = text.strip()
        if not cleaned:
            raise LiveExecutionError("Введите текст запроса")
        if len(cleaned) > _MAX_TEXT_LENGTH:
            raise LiveExecutionError(
                f"Текст запроса не должен превышать {_MAX_TEXT_LENGTH} символов"
            )
        return cleaned

    def start(
        self,
        workspace_id: str,
        text: str,
        created_by: str = "",
        monitor_id: str | None = None,
        prompt: str | None = None,
    ) -> dict[str, Any]:
        cleaned = self._validate(text)
        workspace = str(workspace_id)
        with self._lock:
            if any(
                record.get("workspace_id") == workspace
                and record.get("status") in _ACTIVE_STATUSES
                for record in self._records
            ):
                raise LiveExecutionError(
                    "В этом рабочем пространстве уже выполняется Live-задача"
                )
            record = {
                "id": "le-" + secrets.token_hex(8),
                "workspace_id": workspace,
                "text": cleaned,
                "status": "queued",
                "created_at": _now(),
                "started_at": None,
                "finished_at": None,
                "created_by": str(created_by or ""),
                "monitor_id": None if monitor_id is None else str(monitor_id),
                "prompt": _short(prompt, 12000) if prompt is not None else cleaned,
                "summary": "",
                "error": "",
                "steps": [],
                "step_count": 0,
                "elapsed_ms": 0,
            }
            previous = list(self._records)
            self._records.append(record)
            self._trim_locked(workspace)
            try:
                self._save_locked()
            except Exception as error:
                self._records = previous
                raise LiveExecutionError(
                    f"Не удалось сохранить задачу выполнения Live: {_short(error, 250)}"
                ) from None
            result = copy.deepcopy(record)
            if self._start_thread:
                try:
                    self._spawn_worker_locked(record["id"])
                except Exception as error:
                    record["status"] = "failed"
                    record["error"] = "Не удалось запустить обработку Live: " + _short(error, 250)
                    record["finished_at"] = _now()
                    try:
                        self._save_locked()
                    except Exception:
                        pass
                    raise LiveExecutionError(
                        "Не удалось запустить обработку Live"
                    ) from None
        return result

    def process_now(self, request_id: str) -> dict[str, Any] | None:
        """Run a queued record synchronously (tests / non-threaded use)."""
        return self._process(request_id)

    def stop_active(self, workspace_id: str, reason: str = "Сеанс остановлен") -> int:
        message = _short(reason or "Сеанс остановлен", 300)
        with self._lock:
            changed = 0
            for record in self._records:
                if record.get("workspace_id") == workspace_id and record.get("status") in _ACTIVE_STATUSES:
                    record["status"] = "stopped"
                    record["error"] = message
                    record["finished_at"] = _now()
                    changed += 1
            if changed:
                try:
                    self._save_locked()
                except Exception:
                    pass
            return changed

    # ------------------------------------------------------------------ workers
    def _spawn_worker_locked(self, request_id: str) -> None:
        thread = threading.Thread(
            target=self._process, args=(request_id,),
            name=f"live-exec-{request_id[:12]}", daemon=True,
        )
        thread.start()

    def _record_progress(self, request_id: str, step: dict[str, Any]) -> None:
        """Publish one executed step immediately for the live cursor/feed."""
        with self._lock:
            record = self._find_locked(request_id)
            if record is None or record.get("status") != "running":
                return
            if not isinstance(step, dict):
                return
            steps = record.get("steps")
            if not isinstance(steps, list):
                steps = []
                record["steps"] = steps
            steps.append(copy.deepcopy(step))
            record["step_count"] = len(steps)
            try:
                self._save_locked()
            except Exception:
                pass

    def _process(self, request_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._find_locked(request_id)
            if record is None or record.get("status") != "queued":
                return copy.deepcopy(record) if record else None
            record["status"] = "running"
            record["started_at"] = _now()
            snapshot = copy.deepcopy(record)
            try:
                self._save_locked()
            except Exception:
                pass
        workspace = snapshot["workspace_id"]
        goal = snapshot.get("prompt") or snapshot["text"]
        monitor_id = snapshot.get("monitor_id")
        try:
            agent = self._agent_lookup(workspace)
            if self._capture_fn is None:
                from shadow_ai.platform.windows.capture import capture_display
                capture_fn = capture_display
            else:
                capture_fn = self._capture_fn
            tracker = _CaptureTracker(capture_fn)
            if self._executor_factory is not None:
                executor = self._executor_factory(tracker.monitor)
            else:
                from .windows_executor import WindowsExecutor
                executor = WindowsExecutor(tracker.monitor)
            gate = _AgentGate(agent)
            engine = LiveEngine(
                executor=executor,
                control=gate,
                planner=self._planner,
                grounder=self._grounder,
                providers=self._providers,
                capture=tracker,
                monitor_id=monitor_id,
                on_step=lambda step: self._record_progress(request_id, step),
            )
            outcome = engine.run_turn(goal)
        except Exception as error:
            outcome = {
                "status": "failed",
                "summary": "",
                "error": "Ошибка выполнения Live: " + _short(error, 600),
                "steps": [],
                "step_count": 0,
                "elapsed_ms": 0,
            }
        with self._lock:
            record = self._find_locked(request_id)
            if record is None:
                return None
            if record.get("status") not in _ACTIVE_STATUSES:
                # Stop/Reset may be pressed while the engine is still busy. Keep
                # its terminal status and error, but persist the steps it already
                # observed so the user can see where the attempt went wrong.
                if isinstance(outcome, dict):
                    steps = outcome.get("steps", [])
                    if isinstance(steps, list) and steps:
                        record["steps"] = steps
                        record["step_count"] = len(steps)
                    summary = _short(outcome.get("summary", ""), 1200)
                    if summary:
                        record["summary"] = summary
                    record["elapsed_ms"] = int(outcome.get("elapsed_ms", 0) or 0)
                try:
                    self._save_locked()
                except Exception:
                    pass
                return copy.deepcopy(record)
            status = outcome.get("status") if isinstance(outcome, dict) else "failed"
            if status not in _FINAL_STATUSES:
                status = "failed"
            record["status"] = status
            record["summary"] = _short(outcome.get("summary", ""), 1200) if isinstance(outcome, dict) else ""
            record["error"] = _short(outcome.get("error", ""), 800) if isinstance(outcome, dict) else ""
            steps = outcome.get("steps", []) if isinstance(outcome, dict) else []
            record["steps"] = steps if isinstance(steps, list) else []
            record["step_count"] = len(record["steps"])
            record["elapsed_ms"] = int(outcome.get("elapsed_ms", 0) or 0) if isinstance(outcome, dict) else 0
            record["finished_at"] = _now()
            try:
                self._save_locked()
            except Exception:
                pass
            return copy.deepcopy(record)
