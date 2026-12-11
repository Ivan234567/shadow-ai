#!/usr/bin/env python
# Copyright (c) Shadow AI project.
#
# Вторая часть регрессии: управление участниками, 2FA, выход со всех устройств,
# требование подтверждённой почты.
#
#   py -3.11 shadow\tests\test_rbac_2fa.py [--base http://127.0.0.1:8765]

import argparse
import base64
import hashlib
import hmac
import struct
import sys
import time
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


def totp(secret: str, ts: int = None) -> str:
    pad = "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(secret.upper() + pad)
    counter = int((ts or time.time()) // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 1000000).zfill(6)


def token_of(link: str, key: str) -> str:
    return (parse_qs(urlparse(link).query).get(key) or [""])[0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--suffix", default="r2")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    owner_email = f"owner2-{args.suffix}@shadow.local"
    member_email = f"member2-{args.suffix}@shadow.local"

    # ----------------------------------------------------------- подготовка
    owner = requests.Session()
    reg = owner.post(f"{base}/api/auth/register", json={"email": owner_email, "password": "OwnerPass1!"}, timeout=20).json()
    check("регистрация владельца", reg.get("ok") is True, str(reg))

    # без подтверждённой почты приглашать нельзя
    ws = owner.post(f"{base}/api/workspaces", json={"name": "Team " + args.suffix, "plan": "team"}, timeout=20).json()
    team_id = ws["workspace"]["id"]
    blocked = owner.post(f"{base}/api/workspaces/{team_id}/invites", json={"email": "x@y.ru", "role": "member"}, timeout=20)
    check("приглашение без подтверждённой почты -> 403", blocked.status_code == 403 and blocked.json().get("code") == "email_not_verified",
          str(blocked.status_code) + " " + blocked.text[:120])

    # подтверждаем почту
    link = reg.get("verify_link") or ""
    vt = token_of(link, "verify")
    vr = requests.post(f"{base}/api/auth/verify", json={"token": vt}, timeout=20)
    check("подтверждение почты", vr.status_code == 200, vr.text[:120])
    me = owner.get(f"{base}/api/me", timeout=20).json()
    check("me показывает email_verified", me.get("email_verified") is True, str(me.get("email_verified")))

    # ---------------------------------------------------------- приглашение
    inv = owner.post(f"{base}/api/workspaces/{team_id}/invites",
                     json={"email": member_email, "role": "member"}, timeout=20).json()
    check("приглашение после подтверждения", "invite=" in inv.get("link", ""), str(inv))

    member = requests.Session()
    member.post(f"{base}/api/auth/register", json={"email": member_email, "password": "MemberPass1!"}, timeout=20)
    member.post(f"{base}/api/invites/accept", json={"token": token_of(inv["link"], "invite")}, timeout=20)

    members = owner.get(f"{base}/api/workspaces/{team_id}/members", timeout=20).json()["members"]
    mid = next(m["id"] for m in members if m["email"] == member_email)

    # ------------------------------------------------------------- роли
    r = owner.post(f"{base}/api/workspaces/{team_id}/members/{mid}/role", json={"role": "viewer"}, timeout=20)
    check("смена роли member -> viewer", r.status_code == 200, r.text[:120])

    blocked_run = member.post(f"{base}/api/record/start", json={"session_id": "x"},
                              headers={"X-Workspace": team_id}, timeout=20)
    check("viewer не может запускать (403)", blocked_run.status_code == 403, str(blocked_run.status_code))

    r2 = owner.post(f"{base}/api/workspaces/{team_id}/members/{mid}/role", json={"role": "member"}, timeout=20)
    check("возврат роли member", r2.status_code == 200, r2.text[:120])

    # ------------------------------------------------- 2FA (владелец)
    setup = owner.post(f"{base}/api/auth/2fa/setup", json={}, timeout=20).json()
    secret = setup.get("secret", "")
    check("2FA: секрет выдан", bool(secret), str(setup))

    bad = owner.post(f"{base}/api/auth/2fa/enable", json={"code": "000000"}, timeout=20)
    check("2FA: неверный код отклонён", bad.status_code == 400, str(bad.status_code))

    ok = owner.post(f"{base}/api/auth/2fa/enable", json={"code": totp(secret)}, timeout=20)
    check("2FA: включена", ok.status_code == 200, ok.text[:120])

    no_code = requests.post(f"{base}/api/auth/login", json={"email": owner_email, "password": "OwnerPass1!"}, timeout=20)
    check("вход без кода -> 401 2fa_required",
          no_code.status_code == 401 and no_code.json().get("code") == "2fa_required", no_code.text[:120])

    with_code = requests.post(f"{base}/api/auth/login",
                              json={"email": owner_email, "password": "OwnerPass1!", "code": totp(secret)}, timeout=20)
    check("вход с кодом -> 200", with_code.status_code == 200, with_code.text[:120])

    # ------------------------------------------------------ выход со всех
    other = requests.Session()
    other.post(f"{base}/api/auth/login", json={"email": owner_email, "password": "OwnerPass1!", "code": totp(secret)}, timeout=20)
    check("вторая сессия активна", other.get(f"{base}/api/me", timeout=20).status_code == 200)

    owner.post(f"{base}/api/auth/logout-all", timeout=20)
    check("logout-all: вторая сессия убита", other.get(f"{base}/api/me", timeout=20).status_code == 401)

    # ---------------------------------------------------------- отключение 2FA
    login = requests.Session()
    login.post(f"{base}/api/auth/login", json={"email": owner_email, "password": "OwnerPass1!", "code": totp(secret)}, timeout=20)
    dis = login.post(f"{base}/api/auth/2fa/disable", json={"code": totp(secret)}, timeout=20)
    check("2FA отключена", dis.status_code == 200, dis.text[:120])

    plain = requests.post(f"{base}/api/auth/login", json={"email": owner_email, "password": "OwnerPass1!"}, timeout=20)
    check("вход без кода снова работает", plain.status_code == 200, str(plain.status_code))

    # ---------------------------------------------------- удаление участника
    removed = login.post(f"{base}/api/workspaces/{team_id}/members/{mid}/remove", json={}, timeout=20)
    check("удаление участника", removed.status_code == 200, removed.text[:120])
    member_me = member.get(f"{base}/api/me", timeout=20).json()
    check("участник больше не видит team", len(member_me["workspaces"]) == 1, str(len(member_me["workspaces"])))

    print(f"\nИТОГО: passed={passed} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
