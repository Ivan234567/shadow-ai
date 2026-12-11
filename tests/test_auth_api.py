#!/usr/bin/env python
# Copyright (c) Shadow AI project.
#
# Регрессионный тест API: аккаунты, воркспейсы, изоляция данных, роли, приглашения,
# сброс пароля и подтверждение email. Работает против запущенного сервера.
#
#   py -3.11 shadow\tests\test_auth_api.py [--base http://127.0.0.1:8765]

import argparse
import json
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
    return condition


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--suffix", default="t1")
    ap.add_argument("--data-dir", default=None,
                    help="локальная папка data сервера: если старых сессий нет, тест создаст одну")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    def token_of(link, key):
        return (parse_qs(urlparse(link).query).get(key) or [""])[0]

    # ---------------------------------------------------------------- user A
    a = requests.Session()
    reg = a.post(f"{base}/api/auth/register",
                 json={"email": f"owner-{args.suffix}@shadow.local", "password": "OwnerPass1!"},
                 timeout=20).json()
    check("регистрация A", reg.get("ok") is True, str(reg))
    check("A: письмо-подтверждение ушло в outbox", "verify_link" in reg)

    # подтверждаем почту сразу: приглашения и смена ролей требуют verified
    vt_early = token_of(reg.get("verify_link") or "", "verify")
    requests.post(f"{base}/api/auth/verify", json={"token": vt_early}, timeout=20)

    me = a.get(f"{base}/api/me", timeout=20).json()
    check("A: одно пространство, роль owner",
          len(me["workspaces"]) == 1 and me["active_workspace"]["role"] == "owner", str(me.get("active_workspace")))

    sessions = a.get(f"{base}/api/sessions", timeout=20).json()
    has_unclaimed = len(sessions.get("unclaimed") or []) > 0
    if has_unclaimed:
        check("A: сессий нет, но есть unclaimed", sessions["sessions"] == [], str(sessions.get("unclaimed")))
        imp = a.post(f"{base}/api/recordings/import", json={}, timeout=60).json()
        check("A: импорт старых сессий", len(imp.get("imported", [])) > 0, str(imp))
    else:
        print("[skip] unclaimed пуст: папки уже привязаны (база не первая)")

    sessions = a.get(f"{base}/api/sessions", timeout=20).json()
    if not sessions["sessions"] and args.data_dir:
        # на «грязной» базе все папки уже разобраны — делаем свою
        from pathlib import Path

        fake = Path(args.data_dir) / f"session_test_{args.suffix}"
        fake.mkdir(parents=True, exist_ok=True)
        (fake / "events.jsonl").write_text(
            '{"action": "key", "value": "hi", "timestamp": "2026-01-01T00:00:00Z"}\n', encoding="utf-8")
        (fake / "playbook.txt").write_text("## Overall Goal\ntest playbook\n", encoding="utf-8")
        a.post(f"{base}/api/recordings/import", json={}, timeout=60)
        sessions = a.get(f"{base}/api/sessions", timeout=20).json()

    check("A: сессия появилась", len(sessions["sessions"]) >= 1, str(sessions["sessions"]))
    sid = sessions["sessions"][0]["id"]

    detail = a.get(f"{base}/api/sessions/{sid}", timeout=20)
    check("A: карточка сессии доступна", detail.status_code == 200)

    # --------------------------------------------------------------- workspaces
    ws = a.post(f"{base}/api/workspaces", json={"name": "Закупки t1", "plan": "team"}, timeout=20).json()
    team_id = ws["workspace"]["id"]
    check("A: создал team-пространство", bool(team_id), str(ws))

    inv = a.post(f"{base}/api/workspaces/{team_id}/invites",
                 json={"email": f"member-{args.suffix}@shadow.local", "role": "member"}, timeout=20).json()
    check("A: приглашение создано", "invite=" in inv.get("link", ""), str(inv))
    invite_token = token_of(inv["link"], "invite")

    # ---------------------------------------------------------------- user B
    b = requests.Session()
    b.post(f"{base}/api/auth/register",
           json={"email": f"member-{args.suffix}@shadow.local", "password": "MemberPass1!"}, timeout=20)
    me_b = b.get(f"{base}/api/me", timeout=20).json()
    check("B: своё личное пространство", len(me_b["workspaces"]) == 1, str(me_b["workspaces"]))

    acc = b.post(f"{base}/api/invites/accept", json={"token": invite_token}, timeout=20).json()
    check("B: принял приглашение", acc.get("ok") is True, str(acc))

    me_b = b.get(f"{base}/api/me", timeout=20).json()
    roles = {w["id"]: w["member_role"] for w in me_b["workspaces"]}
    check("B: два пространства, в team роль member",
          len(me_b["workspaces"]) == 2 and roles.get(team_id) == "member", str(roles))

    team_sessions = b.get(f"{base}/api/sessions", headers={"X-Workspace": team_id}, timeout=20).json()
    check("B: в team пусто (изоляция)", len(team_sessions["sessions"]) == 0, str(team_sessions))

    foreign = b.get(f"{base}/api/sessions/{sid}", headers={"X-Workspace": team_id}, timeout=20)
    check("B: чужая сессия недоступна", foreign.status_code in (403, 404), str(foreign.status_code))

    # ---------------------------------------------------------------- роли
    import os
    from pathlib import Path

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        dsn_file = Path(__file__).resolve().parents[1] / "web" / "data" / "db.url"
        dsn = dsn_file.read_text(encoding="utf-8").strip() if dsn_file.exists() else ""
    if dsn:
        import psycopg

        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(
                "UPDATE memberships SET role='viewer' WHERE workspace_id=%s AND role='member'",
                (team_id,),
            )
        blocked = b.post(f"{base}/api/record/start", json={"session_id": "viewer_test"},
                         headers={"X-Workspace": team_id}, timeout=20)
        check("viewer: запуск запрещён (403)", blocked.status_code == 403, str(blocked.status_code))
    else:
        print("[skip] проверка ролей: нет DSN")

    # ------------------------------------------------------- сброс пароля
    forgot = requests.post(f"{base}/api/auth/forgot", json={"email": f"owner-{args.suffix}@shadow.local"}, timeout=20).json()
    reset_link = forgot.get("dev_link") or ""
    check("сброс: dev-ссылка выдана", "reset=" in reset_link, str(forgot))

    rt = token_of(reset_link, "reset")
    r = a.post(f"{base}/api/auth/reset", json={"token": rt, "password": "NewOwnerPass1!"}, timeout=20)
    check("сброс: пароль изменён", r.status_code == 200, r.text[:120])

    old = requests.post(f"{base}/api/auth/login",
                        json={"email": f"owner-{args.suffix}@shadow.local", "password": "OwnerPass1!"}, timeout=20)
    check("старый пароль больше не работает", old.status_code == 401)

    new = requests.post(f"{base}/api/auth/login",
                        json={"email": f"owner-{args.suffix}@shadow.local", "password": "NewOwnerPass1!"}, timeout=20)
    check("новый пароль работает", new.status_code == 200)

    # ------------------------------------------------ подтверждение почты
    me_after = requests.get(f"{base}/api/me", cookies=new.cookies, timeout=20)
    if me_after.status_code == 200:
        check("почта подтверждена", me_after.json().get("email_verified") is True, me_after.text[:120])
    vt = token_of(reg.get("verify_link") or "", "verify")
    if vt:
        vr2 = requests.post(f"{base}/api/auth/verify", json={"token": vt}, timeout=20)
        check("токен подтверждения одноразовый", vr2.status_code == 400, vr2.text[:120])

    # ------------------------------------------------ повторный логин невалиден
    logout = a.post(f"{base}/api/auth/logout", timeout=20)
    check("logout", logout.status_code == 200)
    check("после logout сессия невалидна", a.get(f"{base}/api/me", timeout=20).status_code == 401)

    print(f"\nИТОГО: passed={passed} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
