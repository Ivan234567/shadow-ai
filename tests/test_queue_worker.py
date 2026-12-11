#!/usr/bin/env python
# Copyright (c) Shadow AI project.
#
# Проверка воркера очереди и расписаний БЕЗ запуска агента:
# start_run подменяется заглушкой, которая сразу закрывает прогон.
#
# Запуск (отдельная БД, сервер на ней не нужен):
#   $env:DATABASE_URL="postgresql://postgres@127.0.0.1:5433/shadow_queue_test"
#   py -3.11 shadow-ai\tests\test_queue_worker.py

import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
sys.path.insert(0, str(WEB))

import auth  # noqa: E402
import db  # noqa: E402
import jobqueue  # noqa: E402
import playbooks  # noqa: E402
import runs  # noqa: E402
import schedules  # noqa: E402

passed = failed = 0


def check(name, condition, detail=""):
    global passed, failed
    if condition:
        passed += 1
        print(f"[ok  ] {name}")
    else:
        failed += 1
        print(f"[FAIL] {name} {detail}")


def main() -> int:
    db.init_db()
    print("db:", db.info())

    email = f"queue-{int(time.time())}@shadow.local"
    created = auth.create_user(email, "QueuePass1!")
    user_id = created["user_id"]
    ws_id = created["workspace"]["id"]

    # ---- параметры и подстановка
    text = "Счета за {месяц} в {файл}"
    check("параметры извлечены", playbooks.extract_params(text) == ["месяц", "файл"],
          str(playbooks.extract_params(text)))
    check("подстановка", playbooks.substitute(text, {"месяц": "ноябрь", "файл": "a.xlsx"})
          == "Счета за ноябрь в a.xlsx")

    pb = playbooks.create_playbook(ws_id, "Тестовый регламент", user_id)
    ver = playbooks.add_version(ws_id, pb["id"], text, goal="Выгрузить за {месяц}",
                                source_session_id="sess-1", created_by=user_id, note="тест")
    check("версия добавлена", ver["version"] == 1, str(ver))

    # ---- расписания: арифметика
    now = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
    check("daily 09:00 -> завтра 09:00", schedules.next_run("daily", "09:00", None, now)
          == now.replace(hour=9, minute=0) + timedelta(days=1))
    check("daily 11:00 -> сегодня", schedules.next_run("daily", "11:00", None, now)
          == now.replace(hour=11, minute=0))
    check("hourly -> следующий час", schedules.next_run("hourly", "00:30", None, now)
          == now.replace(minute=30))
    weekly = schedules.next_run("weekly", "09:00", 0, now)  # понедельник
    check("weekly -> понедельник", weekly.weekday() == 0 and weekly > now, str(weekly))

    # ---- очередь с заглушкой вместо агента
    started = {}

    def fake_start_run(workspace_id, session_id, playbook_text, goal, max_steps, params,
                       playbook_id, version_id):
        run = runs.create_run(workspace_id, session_id, goal, max_steps, "fake",
                              playbook_id=playbook_id, version_id=version_id, params=params)
        started["run_id"] = run["id"]
        started["text"] = playbook_text
        started["goal"] = goal
        # сразу завершаем прогон, чтобы воркер не ждал
        runs.finish_run(run["id"], "done", 1, 100, 10)
        return run["id"]

    jobqueue.start_worker(fake_start_run)

    q = jobqueue.enqueue(ws_id, "sess-1", pb["id"], ver["id"],
                         {"месяц": "ноябрь", "файл": "report.xlsx"}, created_by=user_id)
    check("задача поставлена", q["status"] == "queued", str(q))

    deadline = time.time() + 25
    status = None
    while time.time() < deadline:
        row = db.one("SELECT * FROM job_queue WHERE id = ?", (q["id"],))
        status = row["status"]
        if status in ("done", "failed"):
            break
        time.sleep(1)

    check("задача выполнена воркером", status == "done", str(status))
    check("подстановка параметров дошла до раннера",
          started.get("text") == "Счета за ноябрь в report.xlsx", str(started.get("text")))
    check("цель тоже подставлена", "ноябрь" in (started.get("goal") or ""), str(started.get("goal")))

    row = db.one("SELECT run_id FROM job_queue WHERE id = ?", (q["id"],))
    check("прогон привязан к задаче", bool(row["run_id"]), str(row))

    # ---- отмена в очереди
    q2 = jobqueue.enqueue(ws_id, "sess-1", pb["id"], ver["id"], {}, created_by=user_id)
    cancelled = jobqueue.cancel(q2["id"], ws_id)
    check("отмена в очереди", cancelled is True)
    row2 = db.one("SELECT status FROM job_queue WHERE id = ?", (q2["id"],))
    check("статус cancelled", row2["status"] == "cancelled", str(row2["status"]))

    print(f"\nИТОГО: passed={passed} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
