# Copyright (c) Shadow AI project.
#
# Прогоны: создание, шаги, финализация, выборка. Всё в Postgres.

import json
import secrets
from datetime import datetime, timezone

import db

# Цены DeepSeek Flash, $ за 1M токенов (off-peak). Используется для оценки стоимости.
PRICE_IN_PER_M = 0.15
PRICE_OUT_PER_M = 0.60

STATUSES = ("running", "done", "failed", "stopped", "limit")
STATUS_LABELS = {
    "running": "выполняется",
    "done": "выполнено",
    "failed": "провал",
    "stopped": "остановлено",
    "limit": "лимит шагов",
}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def create_run(workspace_id: str, session_id: str, goal: str, max_steps: int, model: str,
               playbook_id: str = "", version_id: str = "", params: dict = None) -> dict:
    run_id = secrets.token_hex(10)
    db.execute(
        """INSERT INTO runs (id, workspace_id, session_id, run_name, goal, status, max_steps,
           model, started_at, playbook_id, playbook_version_id, params)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (run_id, workspace_id, session_id, None, goal, "running", max_steps, model, _now(),
         playbook_id or None, version_id or None,
         json.dumps(params or {}, ensure_ascii=False)),
    )
    return {"id": run_id}


def set_run_name(run_id: str, run_name: str) -> None:
    db.execute("UPDATE runs SET run_name = ? WHERE id = ?", (run_name, run_id))


def add_step(run_id: str, idx: int, action_type: str, action: str, thought: str,
             outcome: str, before: str, after: str, tokens_in: int = 0, tokens_out: int = 0) -> None:
    db.execute(
        """INSERT INTO run_steps
           (run_id, idx, action_type, action, thought, outcome, screenshot_before, screenshot_after,
            tokens_in, tokens_out, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (run_id, idx, action_type, action, thought, outcome, before, after, tokens_in, tokens_out, _now()),
    )


def finish_run(run_id: str, status: str, steps: int, tokens_in: int, tokens_out: int,
               error: str = "") -> None:
    if status not in STATUSES:
        status = "failed"
    row = db.one("SELECT started_at FROM runs WHERE id = ?", (run_id,))
    duration_ms = None
    if row:
        try:
            started = datetime.fromisoformat(row["started_at"])
            duration_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
        except ValueError:
            duration_ms = None

    db.execute(
        """UPDATE runs SET status = ?, steps = ?, tokens_in = ?, tokens_out = ?,
           finished_at = ?, duration_ms = ?, error = ? WHERE id = ?""",
        (status, steps, tokens_in, tokens_out, _now(), duration_ms, (error or "")[:500], run_id),
    )


def _row_to_run(row) -> dict:
    d = dict(row)
    cost_in = (d.get("tokens_in") or 0) / 1_000_000 * PRICE_IN_PER_M
    cost_out = (d.get("tokens_out") or 0) / 1_000_000 * PRICE_OUT_PER_M
    d["cost_usd"] = round(cost_in + cost_out, 6)
    d["status_label"] = STATUS_LABELS.get(d.get("status"), d.get("status"))
    return d


def finalize_if_running(run_id: str, status: str) -> None:
    """Финализировать прогон, если раннер не успел (падение/остановка процесса)."""
    row = db.one("SELECT status FROM runs WHERE id = ?", (run_id,))
    if not row or row["status"] != "running":
        return
    agg = db.one(
        """SELECT COUNT(*) AS c, COALESCE(SUM(tokens_in),0) AS ti, COALESCE(SUM(tokens_out),0) AS tout
           FROM run_steps WHERE run_id = ?""",
        (run_id,),
    )
    finish_run(run_id, status, int(agg["c"] or 0), int(agg["ti"] or 0), int(agg["tout"] or 0))


def list_runs(workspace_id: str, session_id: str = None, limit: int = 50) -> list:
    if session_id:
        rows = db.all_(
            """SELECT * FROM runs WHERE workspace_id = ? AND session_id = ?
               ORDER BY started_at DESC LIMIT ?""",
            (workspace_id, session_id, limit),
        )
    else:
        rows = db.all_(
            "SELECT * FROM runs WHERE workspace_id = ? ORDER BY started_at DESC LIMIT ?",
            (workspace_id, limit),
        )
    return [_row_to_run(r) for r in rows]


def get_run(workspace_id: str, run_id: str):
    row = db.one("SELECT * FROM runs WHERE workspace_id = ? AND id = ?", (workspace_id, run_id))
    if not row:
        return None
    run = _row_to_run(row)
    steps = [dict(s) for s in db.all_(
        "SELECT * FROM run_steps WHERE run_id = ? ORDER BY idx", (run_id,))]
    run["steps_detail"] = steps
    return run
