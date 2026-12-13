# Copyright (c) Shadow AI project.
#
# Аутентификация без внешних сервисов:
#   * пароли — scrypt (stdlib hashlib), соль на пользователя;
#   * сессии — opaque-токен в HttpOnly-cookie, в БД хранится только SHA-256 токена;
#     (JWT не используем: токен нельзя отозвать, а нам нужен именно отзыв)
#   * воркспейсы и роли — обычные таблицы;
#   * всё пишется в audit_log.

import base64
import hashlib
import hmac
import json
import re
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone

import db

# scrypt: n=2^14, r=8, p=1 — ~100 мс на проверку, безопасно и без зависимостей
_SCRYPT_N = 2 ** 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_DKLEN = 32

SESSION_TTL_DAYS = 365  # вход живёт год и продлевается при активности
SESSION_COOKIE = "shadow_session"
MAX_FAILED_LOGINS = 5
FAILED_LOGIN_WINDOW_MIN = 10
ROLES = ("owner", "admin", "member", "viewer")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def validate_email(email: str) -> bool:
    return bool(EMAIL_RE.match(email or ""))


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    if len(password or "") < 8:
        raise ValueError("Пароль должен быть не короче 8 символов")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt,
        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_hex, hash_hex = stored.split("$")
        if algo != "scrypt":
            return False
        digest = hashlib.scrypt(
            (password or "").encode("utf-8"), salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(hash_hex) // 2,
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


# ------------------------------------------------------------------- sessions
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_id: str, user_agent: str = "", ip: str = "") -> str:
    token = secrets.token_urlsafe(32)
    created = now()
    db.execute(
        """INSERT INTO auth_sessions
           (id, user_id, token_hash, created_at, last_seen_at, expires_at, user_agent, ip)
           VALUES (?,?,?,?,?,?,?,?)""",
        (
            secrets.token_hex(8), user_id, _token_hash(token),
            iso(created), iso(created), iso(created + timedelta(days=SESSION_TTL_DAYS)),
            (user_agent or "")[:400], ip or "",
        ),
    )
    return token


def resolve_session(token: str):
    """Вернуть {user, workspaces, active_workspace, role} или None."""
    if not token:
        return None
    row = db.one(
        "SELECT * FROM auth_sessions WHERE token_hash = ? AND revoked_at IS NULL",
        (_token_hash(token),),
    )
    if not row:
        return None

    expires = datetime.fromisoformat(row["expires_at"])
    if expires <= now():
        return None

    user = db.one("SELECT * FROM users WHERE id = ? AND status = 'active'", (row["user_id"],))
    if not user:
        return None

    # скользящее продление: активный пользователь не разлогинивается
    ttl = timedelta(days=SESSION_TTL_DAYS)
    renewed = expires - now() < ttl - timedelta(days=1)
    if renewed:
        db.execute(
            "UPDATE auth_sessions SET last_seen_at = ?, expires_at = ? WHERE id = ?",
            (iso(now()), iso(now() + ttl), row["id"]),
        )
    else:
        db.execute("UPDATE auth_sessions SET last_seen_at = ? WHERE id = ?", (iso(now()), row["id"]))

    rows = db.all_(
        """SELECT w.*, m.role AS member_role FROM memberships m
           JOIN workspaces w ON w.id = m.workspace_id
           WHERE m.user_id = ? ORDER BY w.created_at""",
        (user["id"],),
    )
    workspaces = [dict(r) for r in rows]

    return {
        "user": {
            "id": user["id"],
            "email": user["email"],
            "display_name": user["display_name"],
            "created_at": user["created_at"],
        },
        "workspaces": workspaces,
        "session_id": row["id"],
        "token": token,
    }


def revoke_session(token: str) -> bool:
    cur = db.execute(
        "UPDATE auth_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
        (iso(now()), _token_hash(token)),
    )
    return cur.rowcount > 0


def revoke_all_sessions(user_id: str) -> None:
    db.execute(
        "UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
        (iso(now()), user_id),
    )


# -------------------------------------------------------------- users/workspaces
def create_user(email: str, password: str, display_name: str = "") -> dict:
    email = normalize_email(email)
    if not validate_email(email):
        raise ValueError("Некорректный email")
    if db.one("SELECT id FROM users WHERE email = ?", (email,)):
        raise ValueError("Пользователь с таким email уже существует")

    user_id = secrets.token_hex(12)
    db.execute(
        """INSERT INTO users (id, email, password_hash, display_name, created_at)
           VALUES (?,?,?,?,?)""",
        (user_id, email, hash_password(password), (display_name or email.split("@")[0])[:80], iso(now())),
    )
    workspace = create_workspace(user_id, "Личное", plan="solo")
    return {"user_id": user_id, "workspace": workspace}


_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})


def _slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (name or "").lower().translate(_TRANSLIT)).strip("-")
    base = base or "ws"
    slug, i = base, 1
    while db.one("SELECT id FROM workspaces WHERE slug = ?", (slug,)):
        i += 1
        slug = f"{base}-{i}"
    return slug


def create_workspace(owner_id: str, name: str, plan: str = "solo") -> dict:
    ws_id = secrets.token_hex(12)
    slug = _slugify(name)
    db.execute(
        "INSERT INTO workspaces (id, name, slug, plan, owner_id, created_at) VALUES (?,?,?,?,?,?)",
        (ws_id, name or "Workspace", slug, plan, owner_id, iso(now())),
    )
    db.execute(
        "INSERT INTO memberships (user_id, workspace_id, role, created_at) VALUES (?,?,?,?)",
        (owner_id, ws_id, "owner", iso(now())),
    )
    audit(ws_id, owner_id, "workspace.created", target=ws_id, meta={"name": name, "plan": plan})
    return {"id": ws_id, "name": name, "slug": slug, "plan": plan, "role": "owner"}


def add_member(workspace_id: str, user_id: str, role: str = "member") -> None:
    if role not in ROLES:
        raise ValueError("Неизвестная роль")
    db.execute(
        """INSERT INTO memberships (user_id, workspace_id, role, created_at)
           VALUES (?,?,?,?) ON CONFLICT (user_id, workspace_id) DO NOTHING""",
        (user_id, workspace_id, role, iso(now())),
    )
    audit(workspace_id, user_id, "member.added", target=user_id, meta={"role": role})


def role_in(workspace_id: str, user_id: str):
    row = db.one(
        "SELECT role FROM memberships WHERE workspace_id = ? AND user_id = ?",
        (workspace_id, user_id),
    )
    return row["role"] if row else None


# ------------------------------------------------------------------ brute force
def too_many_failures(email: str) -> bool:
    since = iso(now() - timedelta(minutes=FAILED_LOGIN_WINDOW_MIN))
    row = db.one(
        "SELECT COUNT(*) AS c FROM login_attempts WHERE email = ? AND ok = 0 AND created_at > ?",
        (normalize_email(email), since),
    )
    return bool(row and row["c"] >= MAX_FAILED_LOGINS)


def record_attempt(email: str, ip: str, ok: bool) -> None:
    db.execute(
        "INSERT INTO login_attempts (email, ip, ok, created_at) VALUES (?,?,?,?)",
        (normalize_email(email), ip or "", 1 if ok else 0, iso(now())),
    )


def authenticate(email: str, password: str, ip: str = "") -> dict:
    email = normalize_email(email)

    if too_many_failures(email):
        raise ValueError("Слишком много неудачных попыток. Попробуйте через 10 минут.")

    user = db.one("SELECT * FROM users WHERE email = ? AND status = 'active'", (email,))
    ok = bool(user) and verify_password(password, user["password_hash"])
    record_attempt(email, ip, ok)

    if not ok:
        audit(None, user["id"] if user else None, "login.failed", target=email)
        raise ValueError("Неверный email или пароль")

    db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (iso(now()), user["id"]))
    audit(None, user["id"], "login.success", target=email)
    return {"id": user["id"], "email": user["email"], "display_name": user["display_name"]}


# ------------------------------------------------------------------------ audit
def audit(workspace_id, user_id, action: str, target: str = None, meta: dict = None) -> None:
    try:
        db.execute(
            "INSERT INTO audit_log (workspace_id, user_id, action, target, meta, created_at) VALUES (?,?,?,?,?,?)",
            (workspace_id, user_id, action, target,
             json.dumps(meta, ensure_ascii=False) if meta else None, iso(now())),
        )
    except Exception:  # noqa: BLE001 — аудит не должен ломать основной поток
        pass


# ------------------------------------------------------------------------ roles
ROLE_ORDER = {"viewer": 0, "member": 1, "admin": 2, "owner": 3}


def can(role: str, minimum: str) -> bool:
    return ROLE_ORDER.get(role or "", -1) >= ROLE_ORDER.get(minimum, 99)


# -------------------------------------------------------------------- recordings
def create_recording(workspace_id: str, session_id: str, user_id: str, title: str = "") -> dict:
    existing = db.one("SELECT * FROM recordings WHERE session_id = ?", (session_id,))
    if existing:
        if existing["workspace_id"] != workspace_id:
            raise ValueError("Эта сессия уже принадлежит другому пространству")
        return dict(existing)

    rec_id = secrets.token_hex(12)
    db.execute(
        """INSERT INTO recordings (id, workspace_id, session_id, title, created_by, created_at)
           VALUES (?,?,?,?,?,?)""",
        (rec_id, workspace_id, session_id, (title or session_id)[:200], user_id, iso(now())),
    )
    audit(workspace_id, user_id, "recording.created", target=session_id)
    return {"id": rec_id, "workspace_id": workspace_id, "session_id": session_id}


def recording(workspace_id: str, session_id: str):
    return db.one(
        "SELECT * FROM recordings WHERE workspace_id = ? AND session_id = ?",
        (workspace_id, session_id),
    )


def list_recordings(workspace_id: str) -> list:
    return [dict(r) for r in db.all_(
        "SELECT * FROM recordings WHERE workspace_id = ? ORDER BY created_at DESC",
        (workspace_id,),
    )]


def claimed_session_ids() -> set:
    return {r["session_id"] for r in db.all_("SELECT session_id FROM recordings")}


def claim_recording(workspace_id: str, session_id: str, user_id: str) -> dict:
    """Импорт существующей папки data/session_<id> в воркспейс (однократно, глобально)."""
    return create_recording(workspace_id, session_id, user_id)


def rename_recording(workspace_id: str, session_id: str, title: str, user_id: str) -> dict:
    clean = (title or "").strip()[:200]
    if not clean:
        raise ValueError("Название не может быть пустым")
    cur = db.execute(
        "UPDATE recordings SET title = ? WHERE workspace_id = ? AND session_id = ?",
        (clean, workspace_id, session_id),
    )
    if cur.rowcount == 0:
        raise ValueError("Сессия не найдена")
    audit(workspace_id, user_id, "recording.renamed", target=session_id, meta={"title": clean})
    return {"ok": True, "title": clean}


def set_archived(workspace_id: str, session_id: str, archived: bool, user_id: str) -> dict:
    cur = db.execute(
        "UPDATE recordings SET archived_at = ? WHERE workspace_id = ? AND session_id = ?",
        (iso(now()) if archived else None, workspace_id, session_id),
    )
    if cur.rowcount == 0:
        raise ValueError("Сессия не найдена")
    audit(workspace_id, user_id,
          "recording.archived" if archived else "recording.unarchived", target=session_id)
    return {"ok": True, "archived": archived}


def delete_recording(workspace_id: str, session_id: str, user_id: str) -> bool:
    cur = db.execute(
        "DELETE FROM recordings WHERE workspace_id = ? AND session_id = ?",
        (workspace_id, session_id),
    )
    if cur.rowcount:
        audit(workspace_id, user_id, "recording.deleted", target=session_id)
    return bool(cur.rowcount)


def set_recording_goal(workspace_id: str, session_id: str, goal: str, user_id: str) -> dict:
    clean = (goal or "").strip()[:2000]
    cur = db.execute(
        "UPDATE recordings SET goal = ? WHERE workspace_id = ? AND session_id = ?",
        (clean, workspace_id, session_id),
    )
    if cur.rowcount == 0:
        raise ValueError("Сессия не найдена")
    audit(workspace_id, user_id, "recording.goal_saved", target=session_id)
    return {"ok": True, "goal": clean}


def list_audit(workspace_id: str, limit: int = 100) -> list:
    rows = db.all_(
        """SELECT a.id, a.action, a.target, a.meta, a.created_at, u.email
           FROM audit_log a LEFT JOIN users u ON u.id = a.user_id
           WHERE a.workspace_id = ? ORDER BY a.id DESC LIMIT ?""",
        (workspace_id, int(limit)),
    )
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------- invites
def create_invite(workspace_id: str, email: str, role: str, created_by: str, ttl_days: int = 7):
    email = normalize_email(email)
    if not validate_email(email):
        raise ValueError("Некорректный email")
    if role not in ROLES or role == "owner":
        raise ValueError("Недопустимая роль для приглашения")

    token = secrets.token_urlsafe(24)
    invite_id = secrets.token_hex(10)
    db.execute(
        """INSERT INTO invites (id, workspace_id, email, role, token_hash, created_by, created_at, expires_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (invite_id, workspace_id, email, role, _token_hash(token), created_by,
         iso(now()), iso(now() + timedelta(days=ttl_days))),
    )
    audit(workspace_id, created_by, "invite.created", target=email, meta={"role": role})
    return {"id": invite_id, "token": token, "email": email, "role": role, "expires_in_days": ttl_days}


def invite_by_token(token: str):
    row = db.one(
        "SELECT * FROM invites WHERE token_hash = ? AND accepted_at IS NULL",
        (_token_hash(token),),
    )
    if not row:
        return None
    if datetime.fromisoformat(row["expires_at"]) <= now():
        return None
    return row


def accept_invite(token: str, user_id: str) -> str:
    invite = invite_by_token(token)
    if not invite:
        raise ValueError("Приглашение недействительно или истекло")

    ws = db.one("SELECT * FROM workspaces WHERE id = ?", (invite["workspace_id"],))
    if not ws:
        raise ValueError("Пространство не найдено")

    existing = role_in(invite["workspace_id"], user_id)
    if existing:
        db.execute("UPDATE invites SET accepted_at = ? WHERE id = ?", (iso(now()), invite["id"]))
        return invite["workspace_id"]

    db.execute(
        "INSERT INTO memberships (user_id, workspace_id, role, created_at) VALUES (?,?,?,?)",
        (user_id, invite["workspace_id"], invite["role"], iso(now())),
    )
    db.execute("UPDATE invites SET accepted_at = ? WHERE id = ?", (iso(now()), invite["id"]))
    audit(invite["workspace_id"], user_id, "invite.accepted", target=invite["email"])
    return invite["workspace_id"]


def list_invites(workspace_id: str) -> list:
    rows = db.all_(
        "SELECT id, email, role, created_at, expires_at, accepted_at FROM invites WHERE workspace_id = ? ORDER BY created_at DESC",
        (workspace_id,),
    )
    return [dict(r) for r in rows]


def revoke_invite(invite_id: str, workspace_id: str, user_id: str) -> bool:
    cur = db.execute("DELETE FROM invites WHERE id = ? AND workspace_id = ?", (invite_id, workspace_id))
    audit(workspace_id, user_id, "invite.revoked", target=invite_id)
    return cur.rowcount > 0


def list_members(workspace_id: str) -> list:
    rows = db.all_(
        """SELECT u.id, u.email, u.display_name, m.role, m.created_at
           FROM memberships m JOIN users u ON u.id = m.user_id
           WHERE m.workspace_id = ? ORDER BY m.created_at""",
        (workspace_id,),
    )
    return [dict(r) for r in rows]


def set_member_role(workspace_id: str, user_id: str, role: str, actor_id: str) -> None:
    if role not in ROLES:
        raise ValueError("Неизвестная роль")
    current = role_in(workspace_id, user_id)
    if current is None:
        raise ValueError("Пользователь не состоит в пространстве")
    if current == "owner":
        raise ValueError("Нельзя менять роль владельца")
    db.execute(
        "UPDATE memberships SET role = ? WHERE workspace_id = ? AND user_id = ?",
        (role, workspace_id, user_id),
    )
    audit(workspace_id, actor_id, "member.role_changed", target=user_id, meta={"role": role})


def remove_member(workspace_id: str, user_id: str, actor_id: str) -> None:
    current = role_in(workspace_id, user_id)
    if current is None:
        raise ValueError("Пользователь не состоит в пространстве")
    if current == "owner":
        raise ValueError("Нельзя удалить владельца пространства")
    if user_id == actor_id:
        raise ValueError("Нельзя удалить самого себя")
    db.execute("DELETE FROM memberships WHERE workspace_id = ? AND user_id = ?", (workspace_id, user_id))
    audit(workspace_id, actor_id, "member.removed", target=user_id)


# ------------------------------------------------------------- one-time tokens
def issue_user_token(user_id: str, kind: str, ttl_minutes: int = 60) -> str:
    token = secrets.token_urlsafe(32)
    db.execute(
        """INSERT INTO user_tokens (id, user_id, kind, token_hash, created_at, expires_at)
           VALUES (?,?,?,?,?,?)""",
        (secrets.token_hex(8), user_id, kind, _token_hash(token),
         iso(now()), iso(now() + timedelta(minutes=ttl_minutes))),
    )
    return token


def consume_user_token(token: str, kind: str):
    row = db.one(
        "SELECT * FROM user_tokens WHERE token_hash = ? AND kind = ? AND used_at IS NULL",
        (_token_hash(token), kind),
    )
    if not row:
        return None
    if datetime.fromisoformat(row["expires_at"]) <= now():
        return None
    db.execute("UPDATE user_tokens SET used_at = ? WHERE id = ?", (iso(now()), row["id"]))
    return db.one("SELECT * FROM users WHERE id = ?", (row["user_id"],))


def set_password(user_id: str, password: str) -> None:
    db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), user_id))


def mark_email_verified(user_id: str) -> None:
    db.execute("UPDATE users SET email_verified = 1 WHERE id = ?", (user_id,))


def user_by_email(email: str):
    return db.one("SELECT * FROM users WHERE email = ?", (normalize_email(email),))


def get_user(user_id: str):
    return db.one("SELECT * FROM users WHERE id = ?", (user_id,))


# ------------------------------------------------------------------------- 2FA
def _totp_at(secret_b32: str, timestamp: int, digits: int = 6, period: int = 30) -> str:
    pad = "=" * ((8 - len(secret_b32) % 8) % 8)
    key = base64.b32decode(secret_b32.upper() + pad)
    counter = int(timestamp // period)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** digits)).zfill(digits)


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def verify_totp(secret: str, code: str, window: int = 1) -> bool:
    if not secret or not code:
        return False
    now = int(time.time())
    clean = str(code).strip().replace(" ", "")
    for shift in range(-window, window + 1):
        if hmac.compare_digest(_totp_at(secret, now + shift * 30), clean):
            return True
    return False


def start_totp_setup(user_id: str) -> str:
    """Сохраняет секрет как «ожидающий» (totp_enabled=0) и возвращает его."""
    secret = new_totp_secret()
    db.execute("UPDATE users SET totp_secret = ?, totp_enabled = 0 WHERE id = ?", (secret, user_id))
    return secret


def confirm_totp(user_id: str, code: str) -> bool:
    user = get_user(user_id)
    if not user or not user["totp_secret"]:
        return False
    if not verify_totp(user["totp_secret"], code):
        return False
    db.execute("UPDATE users SET totp_enabled = 1 WHERE id = ?", (user_id,))
    audit(None, user_id, "2fa.enabled")
    return True


def disable_totp(user_id: str, code: str) -> bool:
    user = get_user(user_id)
    if not user or not user["totp_enabled"]:
        return False
    if not verify_totp(user["totp_secret"], code):
        return False
    db.execute("UPDATE users SET totp_enabled = 0, totp_secret = NULL WHERE id = ?", (user_id,))
    audit(None, user_id, "2fa.disabled")
    return True


def totp_required(user_id: str) -> bool:
    user = get_user(user_id)
    return bool(user and user["totp_enabled"])
