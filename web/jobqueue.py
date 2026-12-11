# Copyright (c) Shadow AI project.
#
# Очередь исполнения: одна машина — одна мышь — один прогон.
# Задачи берутся из job_queue через FOR UPDATE SKIP LOCKED (Postgres).

import json
import secrets
import threading
import time
from datetime import datetime, timezone

import db
import playbooks
import runs

_busy = False
_worker_thread = None
_lock = threading.Lock()
POLL_SECONDS = 2
RUN_TIMEOUT_SECONDS = 60 * 60
DEFAULT_MAX_STEPS = 20


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def is_busy() -> bool:
    return _busy


def enqueue(workspace_id: str, session_id: str, playbook_id: str, version_id: str,
            params: dict, created_by: str = "", source: str = "manual",
            priority: int = 0) -> dict:
    qid = secrets.token_hex(10)
    db.execute(
        """INSERT INTO job_queue (id, workspace_id, session_id, playbook_id, playbook_version_id,
           params, status, priority, source, created_by, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (qid, workspace_id, session_id, playbook_id or None, version_id or None,
         json.dumps(params or {}, ensure_ascii=False), "queued", int(priority), source,
         created_by, _now()),
    )
    return {"id": qid, "status": "queued", "position": position(qid)}


def position(queue_id: str) -> int:
    row = db.one("SELECT created_at FROM job_queue WHERE id = ?", (queue_id,))
    if not row:
        return 0
    cnt = db.one(
        "SELECT COUNT(*) AS c FROM job_queue WHERE status = 'queued' AND created_at <= ?",
        (row["created_at"],),
    )
    return int(cnt["c"] or 0)


def list_queue(workspace_id: str, limit: int = 50) -> list:
    rows = db.all_(
        """SELECT q.*, p.name AS playbook_name FROM job_queue q
           LEFT JOIN playbooks p ON p.id = q.playbook_id
           WHERE q.workspace_id = ? ORDER BY q.created_at DESC LIMIT ?""",
        (workspace_id, limit),
    )
    out = []
    for r in rows:
        item = dict(r)
        item["position"] = position(item["id"]) if item["status"] == "queued" else 0
        out.append(item)
    return out


def cancel(queue_id: str, workspace_id: str) -> bool:
    cur = db.execute(
        "UPDATE job_queue SET status = 'cancelled', finished_at = ? "
        "WHERE id = ? AND workspace_id = ? AND status = 'queued'",
        (_now(), queue_id, workspace_id),
    )
    return cur.rowcount > 0


def _claim():
    """Атомарно забрать следующую задачу: FOR UPDATE SKIP LOCKED."""
    with db.get_db().transaction():
        row = db.one(
            """SELECT * FROM job_queue WHERE status = 'queued'
               ORDER BY priority DESC, created_at LIMIT 1 FOR UPDATE SKIP LOCKED"""
        )
        if not row:
            return None
        db.execute("UPDATE job_queue SET status = 'running', started_at = ? WHERE id = ?",
                   (_now(), row["id"]))
        return dict(row)


def _finish(queue_id: str, status: str, run_id: str = "", error: str = "") -> None:
    db.execute(
        """UPDATE job_queue SET status = ?, finished_at = ?,
           run_id = COALESCE(NULLIF(?, ''), run_id), error = ? WHERE id = ?""",
        (status, _now(), run_id, (error or "")[:500], queue_id),
    )


def start_worker(start_run):
    """
    start_run(workspace_id, session_id, playbook_text, goal, max_steps, params,
              playbook_id, version_id) -> run_id
    """
    global _worker_thread
    if _worker_thread and _worker_thread.is_alive():
        return

    def loop():
        global _busy
        while True:
            try:
                job = _claim()
                if not job:
                    time.sleep(POLL_SECONDS)
                    continue

                with _lock:
                    _busy = True

                run_id = ""
                try:
                    version = playbooks.get_version(job["workspace_id"], job["playbook_version_id"]) \
                        if job["playbook_version_id"] else None
                    params = json.loads(job["params"] or "{}")

                    text = playbooks.substitute(version["content"], params) if version else ""
                    goal = playbooks.substitute(version["goal"] or "", params) if version else ""
                    playbook_id = version["playbook_id"] if version else None

                    run_id = start_run(
                        workspace_id=job["workspace_id"],
                        session_id=job["session_id"],
                        playbook_text=text,
                        goal=goal,
                        max_steps=DEFAULT_MAX_STEPS,
                        params=params,
                        playbook_id=playbook_id,
                        version_id=job["playbook_version_id"],
                    )
                    if run_id:
                        db.execute("UPDATE job_queue SET run_id = ? WHERE id = ?", (run_id, job["id"]))

                    deadline = time.time() + RUN_TIMEOUT_SECONDS
                    while run_id and time.time() < deadline:
                        r = runs.get_run(job["workspace_id"], run_id)
                        if r and r["status"] != "running":
                            _finish(job["id"],
                                    "done" if r["status"] in ("done", "limit") else "failed",
                                    run_id=run_id, error=r.get("error") or "")
                            break
                        time.sleep(POLL_SECONDS)
                except Exception as e:  # noqa: BLE001
                    _finish(job["id"], "failed", run_id=run_id, error=f"{type(e).__name__}: {e}")
                finally:
                    with _lock:
                        _busy = False
            except Exception:  # noqa: BLE001 — воркер не должен умирать
                time.sleep(POLL_SECONDS)

    _worker_thread = threading.Thread(target=loop, name="shadow-queue", daemon=True)
    _worker_thread.start()
