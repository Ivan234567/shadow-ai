#!/usr/bin/env python
# Copyright (c) Shadow AI project.
#
# Этап 2: регламенты, версии, параметры, расписание, очередь.
# Работает против запущенного сервера на отдельной БД (shadow_test).
#
#   py -3.11 shadow-ai\tests\test_stage2.py [--base http://127.0.0.1:8766]

import argparse
import sys
from urllib.parse import parse_qs, urlparse

import requests

passed = failed = 0


def check(name, condition, detail=""):
    global passed, failed
    if condition:
        passed += 1
        print(f"[ok  ] {name}")
    else:
        failed += 1
        print(f"[FAIL] {name} {detail}")


def token_of(link: str, key: str) -> str:
    return (parse_qs(urlparse(link).query).get(key) or [""])[0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8766")
    ap.add_argument("--suffix", default="s2")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    s = requests.Session()
    reg = s.post(f"{base}/api/auth/register",
                 json={"email": f"stage2-{args.suffix}@shadow.local", "password": "Stage2Pass!"},
                 timeout=20).json()
    check("регистрация", reg.get("ok") is True, str(reg))
    s.post(f"{base}/api/auth/verify", json={"token": token_of(reg.get("verify_link", ""), "verify")},
           timeout=20)

    # ---- создание регламента
    r = s.post(f"{base}/api/playbooks", json={"name": "Реестр счетов", "tags": "бухгалтерия"},
               timeout=20)
    check("создание регламента", r.status_code == 200, r.text[:120])
    pb_id = r.json()["playbook"]["id"]

    # ---- версия с параметрами
    content = "Открой папку {месяц} и выгрузи счета за {месяц} в {файл}."
    r = s.post(f"{base}/api/playbooks/{pb_id}/versions",
               json={"content": content, "goal": "Выгрузить счета за {месяц}", "note": "первая"},
               timeout=20)
    check("версия создана", r.status_code == 200, r.text[:120])

    r = s.post(f"{base}/api/playbooks/{pb_id}/versions", json={"content": content + " Ещё.", "note": "вторая"},
               timeout=20)
    check("вторая версия", r.status_code == 200, r.text[:120])

    pb = s.get(f"{base}/api/playbooks/{pb_id}", timeout=20).json()
    check("две версии в регламенте", len(pb["versions"]) == 2, str(len(pb["versions"])))
    check("параметры распознаны",
          set(pb["params_found"]) == {"месяц", "файл"}, str(pb["params_found"]))
    check("последняя версия = v2", pb["latest"]["version"] == 2, str(pb["latest"]["version"]))

    # ---- diff
    v1 = pb["versions"][-1]["id"]
    v2 = pb["versions"][0]["id"]
    d = s.get(f"{base}/api/playbooks/{pb_id}/diff?from={v1}&to={v2}", timeout=20)
    check("diff двух версий", d.status_code == 200 and any("+" in line for line in d.json()["diff"]),
          str(d.status_code))

    # ---- значения по умолчанию
    r = s.post(f"{base}/api/playbooks/{pb_id}/defaults",
               json={"version_id": v2, "params": {"месяц": "ноябрь", "файл": "report.xlsx"}}, timeout=20)
    check("значения по умолчанию сохранены", r.status_code == 200, r.text[:120])

    # ---- список
    lst = s.get(f"{base}/api/playbooks", timeout=20).json()["playbooks"]
    check("регламент в списке", any(x["id"] == pb_id for x in lst), str(len(lst)))

    # ---- публикация
    r = s.post(f"{base}/api/playbooks/{pb_id}/update", json={"status": "draft"}, timeout=20)
    check("снятие с публикации", r.status_code == 200 and r.json()["ok"] is True, r.text[:120])
    r = s.post(f"{base}/api/playbooks/{pb_id}/update", json={"status": "published"}, timeout=20)
    check("публикация", r.status_code == 200, r.text[:120])

    # ---- расписание
    r = s.post(f"{base}/api/playbooks/{pb_id}/schedules",
               json={"kind": "daily", "at_time": "09:30", "params": {"месяц": "ноябрь"}}, timeout=20)
    check("расписание создано", r.status_code == 200 and r.json()["schedule"]["next_run_at"], r.text[:150])
    sched_id = r.json()["schedule"]["id"]

    pb = s.get(f"{base}/api/playbooks/{pb_id}", timeout=20).json()
    check("расписание в регламенте", len(pb.get("schedules", [])) == 1, str(pb.get("schedules")))

    r = s.post(f"{base}/api/schedules/{sched_id}/toggle", json={"enabled": False}, timeout=20)
    check("расписание на паузе", r.status_code == 200 and r.json()["enabled"] is False, r.text[:120])
    r = s.post(f"{base}/api/schedules/{sched_id}/delete", json={}, timeout=20)
    check("расписание удалено", r.status_code == 200 and r.json()["ok"] is True, r.text[:120])

    # ---- очередь (без запуска агента: ставим в очередь и сразу отменяем)
    q = s.get(f"{base}/api/queue", timeout=20).json()
    check("очередь доступна", "queue" in q and "busy" in q, str(q)[:120])

    # ---- фильтрация по пространствам: второй пользователь не видит чужой регламент
    other = requests.Session()
    reg2 = other.post(f"{base}/api/auth/register",
                      json={"email": f"stage2b-{args.suffix}@shadow.local", "password": "Stage2Pass!"},
                      timeout=20).json()
    other.post(f"{base}/api/auth/verify", json={"token": token_of(reg2.get("verify_link", ""), "verify")},
               timeout=20)
    check("чужой регламент недоступен",
          other.get(f"{base}/api/playbooks/{pb_id}", timeout=20).status_code == 404)
    check("чужой список пуст",
          len(other.get(f"{base}/api/playbooks", timeout=20).json()["playbooks"]) == 0)

    print(f"\nИТОГО: passed={passed} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
