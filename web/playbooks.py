# Copyright (c) Shadow AI project.
#
# Регламенты: сущность, версии, параметры.
#
# Параметры — плейсхолдеры вида {месяц} в тексте регламента. При запуске они
# подставляются в текст и в цель. Значения по умолчанию хранятся в версии (params JSON).

import json
import re
import secrets
from datetime import datetime, timezone

import db

PARAM_RE = re.compile(r"\{([a-zA-Zа-яА-ЯёЁ0-9_ -]{1,40})\}")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def extract_params(text: str) -> list:
    """Имена плейсхолдеров, отсортированные по частоте (важные — выше)."""
    counts, order = {}, []
    for name in PARAM_RE.findall(text or ""):
        key = name.strip()
        if not key:
            continue
        low = key.lower()
        if low not in counts:
            counts[low] = 0
            order.append(key)
        counts[low] += 1
    return sorted(order, key=lambda n: (-counts[n.lower()], order.index(n)))


def substitute(text: str, params: dict) -> str:
    if not text or not params:
        return text or ""
    normalized = {str(k).strip().lower(): v for k, v in params.items()}

    def repl(match):
        key = match.group(1).strip()
        value = normalized.get(key.lower())
        return str(value) if value not in (None, "") else match.group(0)

    return PARAM_RE.sub(repl, text)


# ------------------------------------------------------------------ playbooks
def create_playbook(workspace_id: str, name: str, created_by: str,
                    description: str = "", tags: str = "", status: str = "published") -> dict:
    pb_id = secrets.token_hex(10)
    db.execute(
        """INSERT INTO playbooks (id, workspace_id, name, description, tags, status,
           created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)""",
        (pb_id, workspace_id, (name or "Регламент")[:200], (description or "")[:1000],
         (tags or "")[:300], status if status in ("draft", "published") else "published",
         created_by, _now(), _now()),
    )
    return {"id": pb_id}


def update_playbook(workspace_id: str, playbook_id: str, **fields) -> bool:
    allowed = {"name", "description", "tags", "status", "archived_at"}
    sets, values = [], []
    for key, value in fields.items():
        if key in allowed:
            sets.append(f"{key} = ?")
            values.append(value)
    if not sets:
        return False
    values.extend([_now(), playbook_id, workspace_id])
    cur = db.execute(
        f"UPDATE playbooks SET {', '.join(sets)}, updated_at = ? WHERE id = ? AND workspace_id = ?",
        values,
    )
    return cur.rowcount > 0


def get_playbook(workspace_id: str, playbook_id: str):
    row = db.one("SELECT * FROM playbooks WHERE id = ? AND workspace_id = ?",
                 (playbook_id, workspace_id))
    if not row:
        return None
    pb = dict(row)
    versions = [dict(v) for v in db.all_(
        "SELECT id, version, goal, params, source_session_id, note, created_at "
        "FROM playbook_versions WHERE playbook_id = ? ORDER BY version DESC", (playbook_id,))]
    pb["versions"] = versions
    if versions:
        latest = db.one("SELECT * FROM playbook_versions WHERE playbook_id = ? ORDER BY version DESC LIMIT 1",
                        (playbook_id,))
        pb["latest"] = dict(latest)
        pb["params_found"] = extract_params(latest["content"])
    else:
        pb["latest"] = None
        pb["params_found"] = []
    return pb


def list_playbooks(workspace_id: str, include_archived: bool = False) -> list:
    sql = """SELECT p.*, (SELECT COUNT(*) FROM playbook_versions v WHERE v.playbook_id = p.id) AS versions,
                    (SELECT MAX(version) FROM playbook_versions v WHERE v.playbook_id = p.id) AS latest_version,
                    (SELECT content FROM playbook_versions v WHERE v.playbook_id = p.id
                     ORDER BY version DESC LIMIT 1) AS latest_content
             FROM playbooks p WHERE p.workspace_id = ?"""
    if not include_archived:
        sql += " AND p.archived_at IS NULL"
    sql += " ORDER BY p.updated_at DESC"
    out = []
    for row in db.all_(sql, (workspace_id,)):
        item = dict(row)
        item["params_found"] = extract_params(item.pop("latest_content", "") or "")
        out.append(item)
    return out


def add_version(workspace_id: str, playbook_id: str, content: str, goal: str = "",
                source_session_id: str = "", created_by: str = "", note: str = "") -> dict:
    row = db.one("SELECT COALESCE(MAX(version), 0) AS v FROM playbook_versions WHERE playbook_id = ?",
                 (playbook_id,))
    version = int(row["v"]) + 1
    params = {name: "" for name in extract_params(content)}
    ver_id = secrets.token_hex(10)
    db.execute(
        """INSERT INTO playbook_versions (id, playbook_id, version, content, goal, params,
           source_session_id, note, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (ver_id, playbook_id, version, content, (goal or "")[:2000],
         json.dumps(params, ensure_ascii=False), source_session_id, (note or "")[:500],
         created_by, _now()),
    )
    db.execute("UPDATE playbooks SET updated_at = ? WHERE id = ?", (_now(), playbook_id))
    return {"id": ver_id, "version": version}


def get_version(workspace_id: str, version_id: str):
    row = db.one(
        """SELECT v.*, p.workspace_id, p.name AS playbook_name FROM playbook_versions v
           JOIN playbooks p ON p.id = v.playbook_id
           WHERE v.id = ? AND p.workspace_id = ?""",
        (version_id, workspace_id),
    )
    return dict(row) if row else None


def latest_version(workspace_id: str, playbook_id: str):
    row = db.one(
        """SELECT v.* FROM playbook_versions v JOIN playbooks p ON p.id = v.playbook_id
           WHERE v.playbook_id = ? AND p.workspace_id = ?
           ORDER BY v.version DESC LIMIT 1""",
        (playbook_id, workspace_id),
    )
    return dict(row) if row else None


def find_by_session(workspace_id: str, session_id: str):
    row = db.one(
        """SELECT DISTINCT p.* FROM playbooks p JOIN playbook_versions v ON v.playbook_id = p.id
           WHERE p.workspace_id = ? AND v.source_session_id = ? ORDER BY p.updated_at DESC LIMIT 1""",
        (workspace_id, session_id),
    )
    return dict(row) if row else None


def sync_from_session(workspace_id: str, session_id: str, playbook_text: str, goal: str,
                      created_by: str, session_title: str = "") -> dict:
    """Создать регламент по сессии или добавить новую версию, если текст изменился."""
    pb = find_by_session(workspace_id, session_id)
    if not pb:
        pb = create_playbook(workspace_id, session_title or session_id, created_by,
                             description=f"из демонстрации {session_id}")
        pb_full = {"id": pb["id"]}
    else:
        pb_full = {"id": pb["id"]}

    latest = latest_version(workspace_id, pb["id"])
    if latest and latest["content"].strip() == (playbook_text or "").strip():
        return {"playbook_id": pb["id"], "version": latest["version"], "created": False}

    res = add_version(workspace_id, pb["id"], playbook_text, goal=goal,
                      source_session_id=session_id, created_by=created_by,
                      note="из демонстрации")
    return {"playbook_id": pb["id"], "version": res["version"], "created": True}
