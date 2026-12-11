# Copyright (c) Shadow AI project.
#
# Расписание запусков: daily / hourly / weekly (без полного cron — проще и предсказуемее).
# Тик раз в 30 секунд: если next_run_at наступил — задача ставится в очередь.

import json
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

import db
import playbooks
import jobqueue as job_queue

TICK_SECONDS = 30
KINDS = ("daily", "hourly", "weekly")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def parse_time(at_time: str) -> tuple:
    try:
        hh, mm = (at_time or "09:00").split(":")
        return max(0, min(23, int(hh))), max(0, min(59, int(mm)))
    except (ValueError, AttributeError):
        return 9, 0


def next_run(kind: str, at_time: str, weekday: int = None, now: datetime = None) -> datetime:
    now = now or _now()
    hh, mm = parse_time(at_time)

    if kind == "hourly":
        cand = now.replace(minute=mm, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(hours=1)
        return cand

    if kind == "weekly":
        cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        days = (int(weekday or 0) - cand.weekday()) % 7
        cand += timedelta(days=days)
        if cand <= now:
            cand += timedelta(days=7)
        return cand

    cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if cand <= now:
        cand += timedelta(days=1)
    return cand


def create(workspace_id: str, playbook_id: str, kind: str, at_time: str,
           weekday: int, params: dict, created_by: str) -> dict:
    kind = kind if kind in KINDS else "daily"
    sid = secrets.token_hex(10)
    nxt = next_run(kind, at_time, weekday)
    db.execute(
        """INSERT INTO schedules (id, workspace_id, playbook_id, kind, at_time, weekday, params,
           enabled, next_run_at, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, workspace_id, playbook_id, kind, at_time or "09:00", weekday,
         json.dumps(params or {}, ensure_ascii=False), 1, _iso(nxt), created_by, _iso(_now())),
    )
    return {"id": sid, "next_run_at": _iso(nxt)}


def list_for_playbook(workspace_id: str, playbook_id: str) -> list:
    rows = db.all_(
        "SELECT * FROM schedules WHERE workspace_id = ? AND playbook_id = ? ORDER BY created_at DESC",
        (workspace_id, playbook_id),
    )
    return [dict(r) for r in rows]


def toggle(schedule_id: str, workspace_id: str, enabled: bool) -> dict:
    row = db.one("SELECT * FROM schedules WHERE id = ? AND workspace_id = ?",
                 (schedule_id, workspace_id))
    if not row:
        raise ValueError("Расписание не найдено")
    nxt = _iso(next_run(row["kind"], row["at_time"], row["weekday"])) if enabled else None
    db.execute("UPDATE schedules SET enabled = ?, next_run_at = ? WHERE id = ?",
               (1 if enabled else 0, nxt, schedule_id))
    return {"ok": True, "enabled": bool(enabled), "next_run_at": nxt}


def delete(schedule_id: str, workspace_id: str) -> bool:
    cur = db.execute("DELETE FROM schedules WHERE id = ? AND workspace_id = ?",
                     (schedule_id, workspace_id))
    return cur.rowcount > 0


def _tick() -> int:
    """Поставить в очередь все созревшие расписания. Возвращает число задач."""
    fired = 0
    rows = db.all_(
        "SELECT * FROM schedules WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?",
        (_iso(_now()),),
    )
    for row in rows:
        version = playbooks.latest_version(row["workspace_id"], row["playbook_id"])
        if not version:
            continue
        try:
            params = json.loads(row["params"] or "{}")
            job_queue.enqueue(
                workspace_id=row["workspace_id"],
                session_id=version.get("source_session_id") or "",
                playbook_id=row["playbook_id"],
                version_id=version["id"],
                params=params,
                created_by=row["created_by"] or "",
                source="schedule",
                priority=1,
            )
            nxt = next_run(row["kind"], row["at_time"], row["weekday"])
            db.execute("UPDATE schedules SET next_run_at = ? WHERE id = ?", (_iso(nxt), row["id"]))
            fired += 1
        except Exception as e:  # noqa: BLE001
            print(f"[warn] schedule {row['id']} failed: {e}")
    return fired


def start_scheduler() -> None:
    def loop():
        while True:
            try:
                _tick()
            except Exception as e:  # noqa: BLE001
                print(f"[warn] scheduler tick failed: {e}")
            time.sleep(TICK_SECONDS)

    threading.Thread(target=loop, name="shadow-scheduler", daemon=True).start()
