#!/usr/bin/env python
# Copyright (c) Shadow AI project.
#
# Этап 0: гигиена данных — переименование, архив, удаление, экспорт, журнал.
#
#   py -3.11 shadow\tests\test_stage0.py [--base http://127.0.0.1:8765]

import argparse
import io
import sys
import zipfile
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
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--suffix", default="s0")
    ap.add_argument("--data-dir", default=None,
                    help="папка data сервера: если сессий нет, тест создаст свою")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    s = requests.Session()
    reg = s.post(f"{base}/api/auth/register",
                 json={"email": f"stage0-{args.suffix}@shadow.local", "password": "Stage0Pass!"},
                 timeout=20).json()
    check("регистрация", reg.get("ok") is True, str(reg))
    s.post(f"{base}/api/auth/verify", json={"token": token_of(reg.get("verify_link", ""), "verify")}, timeout=20)

    imp = s.post(f"{base}/api/recordings/import", json={}, timeout=60).json()
    sessions = s.get(f"{base}/api/sessions", timeout=20).json()["sessions"]
    if not sessions and args.data_dir:
        from pathlib import Path

        fake_name = f"stage0_{args.suffix}"
        fake = Path(args.data_dir) / f"session_{fake_name}"
        fake.mkdir(parents=True, exist_ok=True)
        (fake / "events.jsonl").write_text(
            '{"action": "key", "value": "hi", "timestamp": "2026-01-01T00:00:00Z"}\n', encoding="utf-8")
        (fake / "playbook.txt").write_text("## Overall Goal\nstage0 test\n", encoding="utf-8")
        s.post(f"{base}/api/recordings/import", json={}, timeout=60)
        sessions = s.get(f"{base}/api/sessions", timeout=20).json()["sessions"]

    check("есть сессия для теста", len(sessions) >= 1, str(imp))
    if not sessions:
        print("\nНет сессий: запустите тест на базе, где есть data/session_*")
        return 1
    sid = sessions[0]["id"]

    # ---- переименование
    r = s.post(f"{base}/api/sessions/{sid}/rename", json={"title": "Мой регламент"}, timeout=20)
    check("переименование", r.status_code == 200 and r.json()["title"] == "Мой регламент", r.text[:120])
    sessions = s.get(f"{base}/api/sessions", timeout=20).json()["sessions"]
    check("название в списке", sessions[0]["title"] == "Мой регламент", str(sessions[0]))
    det = s.get(f"{base}/api/sessions/{sid}", timeout=20).json()
    check("название в карточке", det.get("title") == "Мой регламент", str(det.get("title")))

    empty = s.post(f"{base}/api/sessions/{sid}/rename", json={"title": "   "}, timeout=20)
    check("пустое название отклонено", empty.status_code == 400, str(empty.status_code))

    # ---- архив
    a = s.post(f"{base}/api/sessions/{sid}/archive", json={"archived": True}, timeout=20)
    check("в архив", a.status_code == 200, a.text[:120])
    check("архив не виден в обычном списке",
          all(x["id"] != sid for x in s.get(f"{base}/api/sessions", timeout=20).json()["sessions"]))
    arch = s.get(f"{base}/api/sessions?archived=1", timeout=20).json()["sessions"]
    check("архив виден с фильтром", any(x["id"] == sid for x in arch))

    u = s.post(f"{base}/api/sessions/{sid}/archive", json={"archived": False}, timeout=20)
    check("возврат из архива", u.status_code == 200)
    check("снова в обычном списке",
          any(x["id"] == sid for x in s.get(f"{base}/api/sessions", timeout=20).json()["sessions"]))

    # ---- экспорт
    pb = s.get(f"{base}/api/sessions/{sid}/export?kind=playbook", timeout=30)
    check("экспорт playbook", pb.status_code == 200 and "attachment" in pb.headers.get("Content-Disposition", ""),
          str(pb.status_code))
    ins = s.get(f"{base}/api/sessions/{sid}/export?kind=instruction", timeout=30)
    check("экспорт инструкции", ins.status_code in (200, 404), str(ins.status_code))

    z = s.get(f"{base}/api/sessions/{sid}/export.zip", timeout=60)
    ok_zip = z.status_code == 200 and z.content[:2] == b"PK"
    names = []
    if ok_zip:
        with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
            names = zf.namelist()
    check("экспорт ZIP", ok_zip and any("playbook" in n for n in names), f"{z.status_code}, files={names[:3]}")

    # ---- журнал
    audit = s.get(f"{base}/api/audit?limit=50", timeout=20).json()["entries"]
    actions = {e["action"] for e in audit}
    check("журнал содержит наши действия",
          {"recording.renamed", "recording.archived", "recording.unarchived"} <= actions, str(sorted(actions)))

    # ---- удаление
    d = s.post(f"{base}/api/sessions/{sid}/delete", json={"purge": False}, timeout=20)
    check("удаление записи без файлов", d.status_code == 200 and d.json().get("ok") is True, d.text[:120])
    check("сессии больше нет", s.get(f"{base}/api/sessions/{sid}", timeout=20).status_code == 404)

    print(f"\nИТОГО: passed={passed} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
