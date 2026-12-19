"""Server-side lifecycle for new runs: start subprocess, stop, confirm, reap."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

from ..playbooks.source import PlaybookError
from .store import ACTIVE_STATUSES, RunError, RunStore


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        import psutil

        return psutil.pid_exists(int(pid))
    except Exception:  # noqa: BLE001
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False


class RunManager:
    def __init__(self, data_root: Path | str, playbook_service, *, runner_script: Path | str | None = None) -> None:
        self.data_root = Path(data_root)
        self.playbooks = playbook_service
        self.store = RunStore(self.data_root / "runs")
        repo_root = Path(__file__).resolve().parents[4]
        self.repo_root = repo_root
        self.runner_script = Path(runner_script) if runner_script else repo_root / "web" / "runners" / "execute_v2.py"
        self._lock = threading.RLock()
        self._processes: dict[str, subprocess.Popen] = {}

    # --------------------------------------------------------------- lifecycle
    def _finish_stale(self, record: dict, error: str) -> None:
        if record.get("status") not in ACTIVE_STATUSES:
            return
        record["status"] = "failed"
        record["error"] = error[:1000]
        now = datetime.now(timezone.utc)
        record["finished_at"] = now.isoformat()
        try:
            started = datetime.fromisoformat(record.get("started_at") or record.get("created_at"))
            record["duration_ms"] = int((now - started).total_seconds() * 1000)
        except (TypeError, ValueError):
            pass
        self.store.save(record)

    def _reap_locked(self) -> None:
        for run_id, process in list(self._processes.items()):
            code = process.poll()
            if code is None:
                continue
            try:
                process.wait(timeout=1)
            except Exception:  # noqa: BLE001
                pass
            self._processes.pop(run_id, None)
            record = self.store.get_any(run_id)
            if record is not None and record.get("status") in ACTIVE_STATUSES:
                self._finish_stale(record, f"Раннер завершился без финального статуса (код {code})")

    def _active_records_locked(self) -> list[dict]:
        self._reap_locked()
        active: list[dict] = []
        if not self.store.root.is_dir():
            return active
        for directory in self.store.root.iterdir():
            if not directory.is_dir():
                continue
            run_id = directory.name
            record = self.store.get_any(run_id)
            if record is None or record.get("status") not in ACTIVE_STATUSES:
                continue
            process = self._processes.get(run_id)
            alive = process.poll() is None if process is not None else _pid_alive(record.get("pid"))
            if alive:
                active.append(record)
            else:
                self._finish_stale(record, "Процесс раннера не найден")
        return active

    def active_run(self) -> dict | None:
        with self._lock:
            active = self._active_records_locked()
            return active[0] if active else None

    def is_active(self) -> bool:
        return self.active_run() is not None

    def start(
        self,
        workspace_id: str,
        playbook_id: str,
        *,
        version_id: str | None = None,
        params: dict | None = None,
        created_by: str = "",
        max_steps: int | None = None,
        timeout_seconds: int | None = None,
    ) -> dict:
        with self._lock:
            if self._active_records_locked():
                raise RunError("Уже идёт другой прогон")
            record = self.playbooks.get(workspace_id, playbook_id)
            if record is None:
                raise PlaybookError("Регламент не найден")
            versions = record.get("versions") or []
            if version_id:
                version = next((item for item in versions if item.get("id") == version_id), None)
            else:
                version = max(versions, key=lambda item: int(item.get("version") or 0)) if versions else None
            if version is None:
                raise PlaybookError("Версия регламента не найдена")
            try:
                if max_steps is not None:
                    max_steps = max(1, min(10000, int(max_steps)))
                if timeout_seconds is not None:
                    timeout_seconds = max(10, min(86400, int(timeout_seconds)))
            except (TypeError, ValueError):
                raise PlaybookError("Некорректные лимиты прогона") from None
            values = {str(key): str(value) for key, value in (params or {}).items()}
            rendered = self.playbooks.render(workspace_id, playbook_id, version["id"], values)
            run = self.store.create(
                workspace_id,
                playbook_id,
                version["id"],
                title=record.get("title") or "Регламент",
                goal=rendered.get("goal", ""),
                params=values,
                max_steps=max_steps,
                timeout_seconds=timeout_seconds,
                created_by=created_by,
                version_number=version.get("version"),
            )
            run_dir = self.store.dir(run["id"])
            log_path = run_dir / "runner.log"
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            try:
                with log_path.open("a", encoding="utf-8", errors="replace") as log:
                    process = subprocess.Popen(
                        [sys.executable, "-u", str(self.runner_script), run["id"]],
                        cwd=str(self.repo_root),
                        env=env,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        creationflags=creationflags,
                    )
            except OSError as error:
                self._finish_stale(run, f"Не удалось запустить раннер: {error}")
                raise RunError("Не удалось запустить раннер") from None
            self._processes[run["id"]] = process
            # The child writes its own pid and progress; do not touch run.json
            # after Popen to avoid racing its first write.
            return self.store.get(workspace_id, run["id"])

    def get(self, workspace_id: str, run_id: str) -> dict | None:
        with self._lock:
            record = self.store.get(workspace_id, run_id)
            if record is None:
                return None
            self._reap_locked()
            record = self.store.get(workspace_id, run_id)
            return record

    def list(self, workspace_id: str) -> list[dict]:
        with self._lock:
            self._reap_locked()
            return self.store.list(workspace_id)

    def request_stop(self, run_id: str, requested_by: str = "") -> bool:
        with self._lock:
            return self.store.request_stop(run_id, requested_by)

    def stop_active(self, requested_by: str = "") -> int:
        with self._lock:
            count = 0
            for record in self._active_records_locked():
                if self.store.request_stop(record["id"], requested_by):
                    count += 1
            return count

    def confirm(
        self,
        workspace_id: str,
        run_id: str,
        request_id: str,
        approved: bool,
        by: str,
    ) -> dict:
        with self._lock:
            record = self.store.get(workspace_id, run_id)
            if record is None:
                raise RunError("Прогон не найден")
            pending = next(
                (
                    item for item in (record.get("confirmations") or [])
                    if item.get("id") == request_id and item.get("status") == "pending"
                ),
                None,
            )
            if pending is None:
                raise RunError("Подтверждение не найдено или уже обработано")
            if record.get("status") not in ("running", "awaiting_confirmation"):
                raise RunError("Прогон уже завершён")
            self.store.write_decision(run_id, request_id, approved, by)
            return record

    def evidence_path(self, workspace_id: str, run_id: str, name: str) -> Path | None:
        record = self.store.get(workspace_id, run_id)
        if record is None:
            return None
        evidence_dir = (self.store.dir(run_id) / "evidence").resolve()
        path = (evidence_dir / name).resolve()
        try:
            path.relative_to(evidence_dir)
        except ValueError:
            return None
        return path if path.is_file() else None
