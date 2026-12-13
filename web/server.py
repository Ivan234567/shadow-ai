# Copyright (c) Shadow AI project.
#
# Локальный сервер прототипа Shadow AI: stdlib-only HTTP + JSON API.
# Ни FastAPI, ни uvicorn не используются — зависимости не нужны вообще.
#
# Запуск:
#   py -3.11 shadow\web\server.py --port 8765
# Открыть:
#   http://127.0.0.1:8765

import argparse
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import auth
import db
import mailer
import playbooks
import jobqueue as job_queue
import runs
import schedules

import paths as app_paths

WEB_DIR = app_paths.CODE_ROOT / "web"
SHADOW_DIR = app_paths.CODE_ROOT
VENDOR_DIR = app_paths.CODE_ROOT / "vendor" / "record-and-run"
# артефакты пишутся в записываемую папку (в бандле код read-only)
DATA_DIR = app_paths.data_dir() / "sessions"          # общая папка для dev и exe
LEGACY_DATA_DIR = VENDOR_DIR / "data"                  # откуда переносим старые сессии
STATIC_DIR = WEB_DIR / "static"
RUNNERS_DIR = WEB_DIR / "runners"
JOBS_DIR = app_paths.data_dir() / "jobs"
CONFIG_PATH = VENDOR_DIR / "configs" / "config.yaml"

PYTHON = sys.executable
JOBS = {}
LOCK = threading.Lock()

# --auth off: локальный режим без логина (для отладки и демо на одной машине)
AUTH_ENABLED = True

LOCAL_SESSION = {
    "user": {"id": "local", "email": "local@shadow.local", "display_name": "Локальный пользователь"},
    "workspaces": [{"id": "local", "name": "Личное", "slug": "local", "plan": "solo", "member_role": "owner"}],
    "session_id": "local",
    "token": "",
}
PUBLIC_API = ("/api/health", "/api/auth/")


# --------------------------------------------------------------------------- util
def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def read_text(path: Path, limit: int = None) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[:limit] if limit else text


def tail(path: Path, limit: int = 12000) -> str:
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def load_config() -> dict:
    import config as app_config

    return app_config.load_raw()


def session_dir(session_id: str) -> Path:
    return DATA_DIR / f"session_{session_id}"


def has_access(workspace_id: str, session_id: str) -> bool:
    """Есть ли у воркспейса доступ к записи (в локальном режиме — ко всем)."""
    if not AUTH_ENABLED:
        return True
    return bool(auth.recording(workspace_id, session_id))


def build_session_zip(session_id: str):
    """Собрать zip с артефактами сессии во временный файл. None, если папки нет."""
    d = session_dir(session_id)
    if not d.exists():
        return None
    tmp = JOBS_DIR / f"export-{session_id}-{uuid.uuid4().hex[:6]}.zip"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(d.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(d))
    return tmp


def count_events(path: Path) -> int:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


# ----------------------------------------------------------------------- sessions
def _session_fs(sid: str) -> dict:
    d = session_dir(sid)
    if not d.exists():
        return {"exists": False, "events": 0, "screenshots": 0, "has_playbook": False,
                "has_instruction": False, "runs": 0, "last_run": None, "created_ts": 0}

    events_file = d / "events.jsonl"
    runs = sorted((p.name for p in d.glob("run_*") if p.is_dir()), reverse=True)
    shots_dir = d / "screenshots"
    return {
        "exists": True,
        "events": count_events(events_file),
        "screenshots": len(list(shots_dir.glob("*.png"))) if shots_dir.exists() else 0,
        "has_playbook": (d / "playbook.txt").exists(),
        "has_instruction": (d / "CLI_Agent_Instruction.md").exists(),
        "runs": len(runs),
        "last_run": runs[0] if runs else None,
        "created_ts": d.stat().st_mtime,
    }



def migrate_legacy_sessions() -> int:
    """Перенести сессии из старой папки проекта в общую (один раз)."""
    import shutil

    if not LEGACY_DATA_DIR.exists():
        return 0
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    moved = 0
    for src in LEGACY_DATA_DIR.glob("session_*"):
        if not src.is_dir():
            continue
        target = DATA_DIR / src.name
        if target.exists():
            continue
        try:
            shutil.copytree(src, target, dirs_exist_ok=True)
            moved += 1
        except OSError:
            continue
    return moved

def ui_file(rel: str) -> Path:
    """Файл интерфейса: сначала из записываемой папки (обновление без пересборки), потом из бандла."""
    override = app_paths.data_dir() / "web" / rel
    return override if override.exists() else (STATIC_DIR / rel)


def ui_version() -> str:
    """Отпечаток интерфейса: клиент сам перезагрузится, когда файл изменится."""
    import hashlib

    parts = []
    candidates = [ui_file("index.html")]
    candidates += sorted((app_paths.CODE_ROOT / "web").glob("*.py"))
    candidates += sorted((app_paths.CODE_ROOT / "web" / "runners").glob("*.py"))
    candidates += sorted((app_paths.CODE_ROOT / "vendor" / "record-and-run" / "src").rglob("*.py"))
    for path in candidates:
        try:
            st = path.stat()
            parts.append(f"{path.name}:{int(st.st_mtime)}:{st.st_size}")
        except OSError:
            continue
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()

def _dir_mtime(session_id: str) -> float:
    """Резервная дата создания сессии: время изменения каталога."""
    try:
        return (DATA_DIR / f"session_{session_id}").stat().st_mtime
    except OSError:
        return 0.0


def list_sessions(workspace_id: str, include_archived: bool = False) -> list:
    """Только записи, привязанные к этому воркспейсу (в локальном режиме — все папки)."""
    if not AUTH_ENABLED:
        pairs = [
            {"session_id": d.name[len("session_"):], "id": "", "title": "", "archived_at": None}
            for d in DATA_DIR.glob("session_*") if d.is_dir()
        ]
    else:
        pairs = auth.list_recordings(workspace_id)

    out = []
    for rec in pairs:
        if rec.get("archived_at") and not include_archived:
            continue
        sid = rec["session_id"]
        fs = _session_fs(sid)
        d = session_dir(sid)

        meta = {}
        if (d / "metadata.json").exists():
            try:
                meta = json.loads(read_text(d / "metadata.json") or "{}")
            except json.JSONDecodeError:
                meta = {}

        active = [
            (jid, j) for jid, j in JOBS.items()
            if j["session"] == sid and j["workspace"] == workspace_id and j["status"] == "running"
        ]

        out.append({
            "id": sid,
            "rec_id": rec["id"],
            "title": rec.get("title") or sid,
            "archived": bool(rec.get("archived_at")),
            "exists": fs["exists"],
            "events": fs["events"],
            "screenshots": fs["screenshots"],
            "has_playbook": fs["has_playbook"],
            "has_instruction": fs["has_instruction"],
            "goal": meta.get("goal", ""),
            "created": datetime.fromtimestamp(
                fs["created_ts"] or (rec.get("created_ts") or 0) or _dir_mtime(sid)
            ).strftime("%Y-%m-%d %H:%M") if (fs["created_ts"] or rec.get("created_ts") or _dir_mtime(sid)) else "",
            "created_ts": fs["created_ts"],
            "runs": fs["runs"],
            "last_run": fs["last_run"],
            "job": active[0][0] if active else None,
            "job_kind": active[0][1]["kind"] if active else None,
        })

    out.sort(key=lambda s: s["created_ts"], reverse=True)
    return out


def unclaimed_sessions() -> list:
    """Папки data/session_*, ещё не привязанные ни к одному воркспейсу."""
    if not DATA_DIR.exists():
        return []
    claimed = auth.claimed_session_ids()
    found = []
    for d in DATA_DIR.glob("session_*"):
        if not d.is_dir():
            continue
        sid = d.name[len("session_"):]
        if sid not in claimed:
            fs = _session_fs(sid)
            if fs["events"] or fs["has_playbook"]:
                found.append({"id": sid, "events": fs["events"], "has_playbook": fs["has_playbook"]})
    return sorted(found, key=lambda x: x["id"], reverse=True)


def session_detail(sid: str) -> dict:
    d = session_dir(sid)
    if not d.exists():
        return {}

    events = []
    events_file = d / "events.jsonl"
    if events_file.exists():
        try:
            with events_file.open("r", encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f):
                    if i >= 60:
                        break
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
        except OSError:
            pass

    runs = []
    for p in sorted((x for x in d.glob("run_*") if x.is_dir()), reverse=True)[:10]:
        log = p / "agent_log.txt"
        runs.append(
            {
                "name": p.name,
                "created": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                "has_log": log.exists(),
                "log_size": log.stat().st_size if log.exists() else 0,
            }
        )

    meta = {}
    if (d / "metadata.json").exists():
        try:
            meta = json.loads(read_text(d / "metadata.json") or "{}")
        except json.JSONDecodeError:
            meta = {}

    shots = sorted((p.name for p in (d / "screenshots").glob("*.png"))) if (d / "screenshots").exists() else []

    return {
        "id": sid,
        "goal": meta.get("goal", ""),
        "metadata": meta,
        "playbook": read_text(d / "playbook.txt", 60000),
        "instruction": read_text(d / "CLI_Agent_Instruction.md", 60000),
        "events": events,
        "event_count": count_events(d / "events.jsonl"),
        "screenshots": shots[-40:],
        "runs": runs,
    }


# --------------------------------------------------------------------------- jobs
def start_job(kind: str, session: str, cmd: list, log_path: Path, extra: dict = None,
              workspace_id: str = "", env_extra: dict = None) -> str:
    jid = uuid.uuid4().hex[:10]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with LOCK:
        JOBS[jid] = {
            "id": jid,
            "kind": kind,
            "session": session,
            "workspace": workspace_id,
            "status": "running",
            "started": now_iso(),
            "finished": None,
            "error": "",
            "log": str(log_path),
            "returncode": None,
            **(extra or {}),
        }

    def run():
        proc = None
        try:
            with log_path.open("w", encoding="utf-8", errors="replace") as log:
                log.write(f"$ {' '.join(str(c) for c in cmd)}\n")
                log.flush()
                proc = subprocess.Popen(
                    [str(c) for c in cmd],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    cwd=str(VENDOR_DIR),
                    env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
                         **(env_extra or {})},
                )
                with LOCK:
                    JOBS[jid]["proc"] = proc
                rc = proc.wait()
        except Exception as e:  # noqa: BLE001
            with LOCK:
                JOBS[jid]["status"] = "failed"
                JOBS[jid]["error"] = str(e)
                JOBS[jid]["finished"] = now_iso()
            return

        with LOCK:
            job = JOBS[jid]
            job["returncode"] = rc
            job["finished"] = now_iso()
            if job["status"] != "stopped":  # не перетираем ручную остановку
                job["status"] = "done" if rc == 0 else "failed"
                if rc != 0:
                    job["error"] = f"exit code {rc}"

        # если раннер не успел закрыть прогон — закрываем сами
        run_id = job.get("run_id")
        if run_id:
            try:
                if job["status"] == "stopped":
                    runs.finalize_if_running(run_id, "stopped")
                elif rc != 0:
                    runs.finalize_if_running(run_id, "failed")
            except Exception as e:  # noqa: BLE001
                print(f"[warn] run finalize failed: {e}")

    threading.Thread(target=run, daemon=True).start()
    return jid


def job_view(jid: str) -> dict:
    job = JOBS.get(jid)
    if not job:
        return {"error": "unknown job"}
    log_path = Path(job["log"])
    data = {k: v for k, v in job.items() if k != "proc"}
    data["log_tail"] = tail(log_path)
    return data


def stop_job(jid: str) -> dict:
    job = JOBS.get(jid)
    if not job:
        return {"error": "unknown job"}
    if job["status"] != "running":
        return {"stopped": False, "reason": "job is not running", "status": job["status"]}

    proc = job.get("proc")
    if proc is None:
        return {"stopped": False, "reason": "process is not started yet"}

    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            timeout=10,
        )
    except Exception as e:  # noqa: BLE001
        return {"stopped": False, "reason": str(e)}

    with LOCK:
        JOBS[jid]["status"] = "stopped"

    if job.get("run_id"):
        try:
            runs.finalize_if_running(job["run_id"], "stopped")
        except Exception:  # noqa: BLE001
            pass

    return {"stopped": True, "job_id": jid}


# ------------------------------------------------------------------------- runner
def runner(name: str) -> list:
    """В бандле раннеры запускаются тем же exe с флагом --runner."""
    if app_paths.FROZEN:
        return [sys.executable, "--runner", name.replace(".py", "")]
    return [PYTHON, "-u", str(RUNNERS_DIR / name)]


def start_recording(session_id: str, workspace_id: str, user_id: str) -> dict:
    sid = session_id or f"rec_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    d = session_dir(sid)
    d.mkdir(parents=True, exist_ok=True)
    stop_flag = JOBS_DIR / f"stop_{sid}.flag"
    stop_flag.parent.mkdir(parents=True, exist_ok=True)
    if stop_flag.exists():
        stop_flag.unlink()

    try:
        if AUTH_ENABLED:
            auth.create_recording(workspace_id, sid, user_id)
    except ValueError as e:
        return {"error": str(e)}

    jid = start_job(
        "record",
        sid,
        runner("record.py") + [str(d), str(stop_flag)],
        JOBS_DIR / f"record_{sid}.log",
        {"stop_flag": str(stop_flag)},
        workspace_id=workspace_id,
    )
    return {"job_id": jid, "session_id": sid}


def stop_recording(session_id: str, workspace_id: str) -> dict:
    for jid, job in JOBS.items():
        if job["kind"] == "record" and job["status"] == "running" and job["workspace"] == workspace_id:
            if session_id and job["session"] != session_id:
                continue
            flag = Path(job.get("stop_flag", ""))
            if flag.parent.exists():
                flag.write_text("stop", encoding="utf-8")
            return {"stopped": True, "job_id": jid, "session_id": job["session"]}
    return {"stopped": False, "reason": "no active recording"}


def start_generate(sid: str, goal: str, workspace_id: str) -> dict:
    if not has_access(workspace_id, sid):
        return {"error": "сессия не найдена в этом пространстве"}
    d = session_dir(sid)
    if not (d / "events.jsonl").exists():
        return {"error": "в этой сессии нет events.jsonl"}
    if goal and AUTH_ENABLED:
        try:
            db.execute("UPDATE recordings SET goal = ? WHERE workspace_id = ? AND session_id = ?",
                       (goal[:2000], workspace_id, sid))
        except Exception:  # noqa: BLE001
            pass
    jid = start_job(
        "generate",
        sid,
        runner("generate.py") + [str(d), goal or "", workspace_id],
        JOBS_DIR / f"generate_{sid}.log",
        workspace_id=workspace_id,
    )
    return {"job_id": jid, "session_id": sid}


def start_execute(sid: str, max_steps: int, workspace_id: str,
                  playbook_text: str = "", goal_override: str = "",
                  playbook_id: str = "", version_id: str = "", params: dict = None) -> dict:
    if not has_access(workspace_id, sid):
        return {"error": "сессия не найдена в этом пространстве"}
    d = session_dir(sid)
    if not playbook_text and not (d / "playbook.txt").exists():
        return {"error": "сначала сгенерируйте playbook"}

    goal = (goal_override or "").strip()
    if not goal and (d / "metadata.json").exists():
        try:
            goal = json.loads(read_text(d / "metadata.json") or "{}").get("goal", "")
        except json.JSONDecodeError:
            goal = ""

    cfg = load_config()
    model = (cfg.get("model") or {}).get("model_name") or ""

    run = runs.create_run(workspace_id, sid, goal, max_steps, model,
                          playbook_id=playbook_id, version_id=version_id, params=params or {})

    run_name = f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    log_path = d / run_name / "agent_log.txt"
    env_extra = {}
    if playbook_text:
        env_extra["SHADOW_PLAYBOOK"] = playbook_text
    if goal:
        env_extra["SHADOW_GOAL"] = goal

    jid = start_job(
        "execute",
        sid,
        runner("execute.py") + [str(d), str(max_steps), run_name, run["id"]],
        log_path,
        {"run_name": run_name, "run_id": run["id"]},
        workspace_id=workspace_id,
        env_extra=env_extra,
    )
    return {"job_id": jid, "session_id": sid, "run_name": run_name, "run_id": run["id"]}


def run_from_queue(workspace_id: str, session_id: str, playbook_text: str, goal: str,
                   max_steps: int, params: dict, playbook_id: str, version_id: str) -> str:
    """Колбэк для воркера очереди: запустить прогон и вернуть его id."""
    res = start_execute(session_id, max_steps, workspace_id,
                        playbook_text=playbook_text, goal_override=goal,
                        playbook_id=playbook_id or "", version_id=version_id or "",
                        params=params or {})
    if res.get("error"):
        raise RuntimeError(res["error"])
    try:
        db.execute("UPDATE job_queue SET job_id = ? WHERE run_id = ?", (res["job_id"], res["run_id"]))
    except Exception:  # noqa: BLE001
        pass
    return res["run_id"]


# ------------------------------------------------------------------------- server
class Handler(BaseHTTPRequestHandler):
    server_version = "ShadowAI/0.1"

    def log_message(self, fmt, *args):  # тише в консоли
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    # ---- helpers
    def send_json(self, data, code=200, set_cookie: str = None):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()
        self.wfile.write(body)

    def cookies(self) -> dict:
        raw = self.headers.get("Cookie") or ""
        out = {}
        for part in raw.split(";"):
            if "=" in part:
                name, value = part.split("=", 1)
                out[name.strip()] = unquote(value.strip())
        return out

    def session_cookie(self, token: str) -> str:
        max_age = auth.SESSION_TTL_DAYS * 86400
        secure = "; Secure" if self.is_https() else ""
        return f"{auth.SESSION_COOKIE}={token}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax{secure}"

    def current_session(self):
        if not AUTH_ENABLED:
            return LOCAL_SESSION
        return auth.resolve_session(self.cookies().get(auth.SESSION_COOKIE, ""))

    def client_ip(self) -> str:
        return (self.headers.get("X-Forwarded-For") or self.client_address[0] or "").split(",")[0].strip()

    def require_auth(self):
        """Вернуть сессию или отправить 401 и вернуть None."""
        session = self.current_session()
        if not session:
            self.send_json({"error": "unauthorized", "code": "auth_required"}, 401)
            return None
        return session

    def is_https(self) -> bool:
        proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
        return proto == "https" or os.environ.get("SHADOW_SECURE_COOKIE") == "1"

    def base_url(self) -> str:
        proto = "https" if self.is_https() else "http"
        host = self.headers.get("Host") or f"127.0.0.1:{self.server.server_address[1]}"
        return f"{proto}://{host}"

    def require_verified(self, session) -> bool:
        """Чувствительные действия (приглашения, роли) — только с подтверждённой почтой."""
        row = auth.get_user(session["user"]["id"])
        if row and not row["email_verified"]:
            self.send_json(
                {"error": "Подтвердите email, чтобы выполнить это действие", "code": "email_not_verified"},
                403,
            )
            return False
        return True

    def active_workspace(self, session, minimum: str = "viewer"):
        """Воркспейс из заголовка X-Workspace (или первый) + проверка роли."""
        workspaces = session.get("workspaces") or []
        if not workspaces:
            self.send_json({"error": "нет рабочего пространства"}, 400)
            return None

        wanted = self.headers.get("X-Workspace") or ""
        ws = next((w for w in workspaces if w["id"] == wanted), None) or workspaces[0]
        role = ws.get("member_role") or auth.role_in(ws["id"], session["user"]["id"]) or ""

        if not auth.can(role, minimum):
            self.send_json(
                {"error": "недостаточно прав", "code": "role_required", "need": minimum, "have": role},
                403,
            )
            return None

        return {"id": ws["id"], "name": ws["name"], "plan": ws.get("plan"), "role": role}

    def send_file(self, path: Path, cache=False, download: str = None):
        if not path.exists() or not path.is_file():
            self.send_json({"error": "not found", "path": str(path)}, 404)
            return
        data = path.read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=60" if cache else "no-store")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    # ---- routes
    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            self.send_file(ui_file("index.html"))
            return
        if path.startswith("/static/"):
            self.send_file(ui_file(path[len("/static/"):]), cache=True)
            return

        if path == "/api/ui/version":
            self.send_json({"version": ui_version()})
            return

        if path == "/api/health":
            cfg = load_config()
            model = cfg.get("model") or {}
            self.send_json(
                {
                    "ok": True,
                    "provider": model.get("provider"),
                    "model": model.get("model_name"),
                    "key_present": bool(os.environ.get("DEEPSEEK_API_KEY")),
                    "data_dir": str(DATA_DIR),
                    "time": now_iso(),
                }
            )
            return

        if path == "/api/me":
            session = self.current_session()
            if not session:
                self.send_json({"error": "unauthorized", "code": "auth_required"}, 401)
                return
            active = None
            if session["workspaces"]:
                ws = self.active_workspace(session, minimum="viewer")
                active = ws
            row = auth.get_user(session["user"]["id"])
            self.send_json(
                {
                    "user": session["user"],
                    "email_verified": bool(row["email_verified"]) if row else (not AUTH_ENABLED),
                    "totp_enabled": bool(row["totp_enabled"]) if row else False,
                    "workspaces": session["workspaces"],
                    "active_workspace": active,
                    "auth_enabled": AUTH_ENABLED,
                    "is_https": self.is_https(),
                }
            )
            return

        # ---- всё остальное требует авторизации
        session = self.require_auth()
        if not session:
            return

        if path == "/api/sessions":
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            include_archived = (query.get("archived") or ["0"])[0] in ("1", "true")
            self.send_json({
                "sessions": list_sessions(ws["id"], include_archived=include_archived),
                "workspace": ws,
                "unclaimed": unclaimed_sessions(),
            })
            return

        if path == "/api/audit":
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            try:
                limit = max(1, min(500, int((query.get("limit") or ["100"])[0])))
            except ValueError:
                limit = 100
            self.send_json({"entries": auth.list_audit(ws["id"], limit)})
            return

        # ---- прогоны
        if path == "/api/runs":
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            sid = (query.get("session") or [None])[0]
            self.send_json({"runs": runs.list_runs(ws["id"], sid) if AUTH_ENABLED else []})
            return

        m_run = re.match(r"^/api/runs/([^/]+)$", path)
        if m_run:
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            run = runs.get_run(ws["id"], m_run.group(1)) if AUTH_ENABLED else None
            if not run:
                self.send_json({"error": "прогон не найден"}, 404)
                return
            self.send_json(run)
            return

        # ---- регламенты
        if path == "/api/playbooks":
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            include_archived = (query.get("archived") or ["0"])[0] in ("1", "true")
            self.send_json({"playbooks": playbooks.list_playbooks(ws["id"], include_archived)
                            if AUTH_ENABLED else []})
            return

        m_diff = re.match(r"^/api/playbooks/([^/]+)/diff$", path)
        if m_diff:
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            a = (query.get("from") or [""])[0]
            b = (query.get("to") or [""])[0]
            va = playbooks.get_version(ws["id"], a)
            vb = playbooks.get_version(ws["id"], b)
            if not va or not vb:
                self.send_json({"error": "версии не найдены"}, 404)
                return
            import difflib

            diff = list(difflib.unified_diff(
                (va["content"] or "").splitlines(), (vb["content"] or "").splitlines(),
                fromfile=f"v{va['version']}", tofile=f"v{vb['version']}", lineterm=""))
            self.send_json({"diff": diff, "from": va["version"], "to": vb["version"]})
            return

        m_playbook = re.match(r"^/api/playbooks/([^/]+)$", path)
        if m_playbook:
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            pb = playbooks.get_playbook(ws["id"], m_playbook.group(1)) if AUTH_ENABLED else None
            if not pb:
                self.send_json({"error": "регламент не найден"}, 404)
                return
            pb["schedules"] = schedules.list_for_playbook(ws["id"], pb["id"])
            pb["runs"] = runs.list_runs(ws["id"], pb.get("latest", {}).get("source_session_id")
                                        if pb.get("latest") else None, limit=10)
            self.send_json(pb)
            return

        if path == "/api/queue":
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            self.send_json({"queue": job_queue.list_queue(ws["id"]) if AUTH_ENABLED else [],
                            "busy": job_queue.is_busy()})
            return

        # ---- экспорт
        m_zip = re.match(r"^/api/sessions/([^/]+)/export\.zip$", path)
        if m_zip:
            sid = m_zip.group(1)
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            if not has_access(ws["id"], sid):
                self.send_json({"error": "forbidden"}, 403)
                return
            archive = build_session_zip(sid)
            if archive is None:
                self.send_json({"error": "сессия не найдена"}, 404)
                return
            try:
                self.send_file(archive, download=f"shadow-{sid}.zip")
            finally:
                try:
                    archive.unlink(missing_ok=True)
                except OSError:
                    pass
            return

        m_exp = re.match(r"^/api/sessions/([^/]+)/export$", path)
        if m_exp:
            sid = m_exp.group(1)
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            if not has_access(ws["id"], sid):
                self.send_json({"error": "forbidden"}, 403)
                return
            kind = (query.get("kind") or ["playbook"])[0]
            name = "CLI_Agent_Instruction.md" if kind == "instruction" else "playbook.txt"
            self.send_file(session_dir(sid) / name, download=name)
            return

        if path.startswith("/api/sessions/"):
            sid = path[len("/api/sessions/"):].strip("/")
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            if not has_access(ws["id"], sid):
                self.send_json({"error": "сессия не найдена в этом пространстве"}, 404)
                return
            detail = session_detail(sid)
            if not detail:
                self.send_json({"error": "session not found"}, 404)
                return
            rec = auth.recording(ws["id"], sid) if AUTH_ENABLED else None
            if rec:
                detail["title"] = rec["title"] or sid
                detail["archived"] = bool(rec["archived_at"])
                detail["goal_template"] = rec["goal"] or ""
            detail["runs_db"] = runs.list_runs(ws["id"], sid) if AUTH_ENABLED else []
            self.send_json(detail)
            return

        if path.startswith("/api/jobs/"):
            jid = path[len("/api/jobs/"):].strip("/")
            job = JOBS.get(jid)
            if not job:
                self.send_json({"error": "unknown job"}, 404)
                return
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            if job.get("workspace") != ws["id"]:
                self.send_json({"error": "forbidden"}, 403)
                return
            self.send_json(job_view(jid))
            return

        # ---- участники и приглашения
        members_match = re.match(r"^/api/workspaces/([^/]+)/(members|invites)$", path)
        if members_match:
            ws_id, what = members_match.group(1), members_match.group(2)
            role = auth.role_in(ws_id, session["user"]["id"])
            if not role:
                self.send_json({"error": "forbidden"}, 403)
                return
            if what == "members":
                self.send_json({"members": auth.list_members(ws_id), "role": role})
            else:
                if not auth.can(role, "admin"):
                    self.send_json({"error": "нужна роль admin", "code": "role_required"}, 403)
                    return
                self.send_json({"invites": auth.list_invites(ws_id), "role": role})
            return

        if path == "/api/artifact":
            sid = (query.get("session") or [""])[0]
            rel = (query.get("file") or [""])[0]
            ws = self.active_workspace(session, minimum="viewer")
            if not ws:
                return
            if not has_access(ws["id"], sid):
                self.send_json({"error": "forbidden"}, 403)
                return
            base = session_dir(sid).resolve()
            target = (base / rel).resolve()
            if not str(target).startswith(str(base)):
                self.send_json({"error": "forbidden"}, 403)
                return
            self.send_file(target)
            return

        self.send_json({"error": "not found", "path": path}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        body = self.read_json()

        # ------------------------------------------------------ auth (публичные)
        if path == "/api/auth/register":
            try:
                result = auth.create_user(
                    body.get("email", ""), body.get("password", ""), body.get("display_name", "")
                )
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            token = auth.create_session(result["user_id"], self.headers.get("User-Agent", ""), self.client_ip())
            auth.audit(result["workspace"]["id"], result["user_id"], "user.registered", target=body.get("email"))

            # письмо-подтверждение (в dev-режиме уходит в data/outbox)
            dev_verify = None
            try:
                vtoken = auth.issue_user_token(result["user_id"], "verify", ttl_minutes=60 * 24 * 7)
                vlink = f"{self.base_url()}/?verify={vtoken}"
                mail = mailer.send_email(
                    body.get("email", ""), "Shadow AI: подтверждение почты",
                    f"Подтвердите адрес (ссылка живёт 7 дней):\n{vlink}\n",
                )
                if not mail.get("sent"):
                    dev_verify = vlink
            except Exception:  # noqa: BLE001 — регистрация не должна падать из-за почты
                pass

            self.send_json(
                {"ok": True, "user_id": result["user_id"], "workspace": result["workspace"],
                 "verify_link": dev_verify, "smtp": mailer.smtp_configured()},
                set_cookie=self.session_cookie(token),
            )
            return

        if path == "/api/auth/login":
            try:
                user = auth.authenticate(body.get("email", ""), body.get("password", ""), self.client_ip())
            except ValueError as e:
                self.send_json({"error": str(e)}, 401)
                return

            if auth.totp_required(user["id"]):
                secret = (auth.get_user(user["id"]) or {})["totp_secret"]
                if not auth.verify_totp(secret, body.get("code", "")):
                    self.send_json(
                        {"error": "Введите код из приложения-аутентификатора", "code": "2fa_required"},
                        401,
                    )
                    return

            token = auth.create_session(user["id"], self.headers.get("User-Agent", ""), self.client_ip())
            auth.audit(None, user["id"], "login.success", target=user["email"])
            self.send_json({"ok": True, "user": user}, set_cookie=self.session_cookie(token))
            return

        if path == "/api/auth/logout":
            token = self.cookies().get(auth.SESSION_COOKIE, "")
            if token:
                auth.revoke_session(token)
            self.send_json({"ok": True}, set_cookie=f"{auth.SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
            return

        if path == "/api/auth/forgot":
            email = body.get("email", "")
            user = auth.user_by_email(email)
            dev_link = None
            if user:
                token = auth.issue_user_token(user["id"], "reset", ttl_minutes=60)
                link = f"{self.base_url()}/?reset={token}"
                mail = mailer.send_email(
                    user["email"], "Shadow AI: сброс пароля",
                    f"Ссылка для сброса пароля (действует 60 минут):\n{link}\n",
                )
                if not mail.get("sent"):
                    dev_link = link
            # ответ одинаковый, чтобы не раскрывать существование аккаунта
            self.send_json({"ok": True, "dev_link": dev_link, "smtp": mailer.smtp_configured()})
            return

        if path == "/api/auth/reset":
            user = auth.consume_user_token(body.get("token", ""), "reset")
            if not user:
                self.send_json({"error": "Ссылка недействительна или истекла"}, 400)
                return
            try:
                auth.set_password(user["id"], body.get("password", ""))
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            auth.revoke_all_sessions(user["id"])
            auth.audit(None, user["id"], "password.reset")
            self.send_json({"ok": True})
            return

        if path == "/api/auth/verify":
            user = auth.consume_user_token(body.get("token", ""), "verify")
            if not user:
                self.send_json({"error": "Ссылка недействительна или истекла"}, 400)
                return
            auth.mark_email_verified(user["id"])
            auth.audit(None, user["id"], "email.verified")
            self.send_json({"ok": True, "email": user["email"]})
            return

        # ------------------------------------------------------ дальше нужна сессия
        session = self.require_auth()
        if not session:
            return

        user_id = session["user"]["id"]

        if path == "/api/auth/logout-all":
            auth.revoke_all_sessions(user_id)
            auth.audit(None, user_id, "sessions.revoked_all")
            self.send_json({"ok": True},
                           set_cookie=f"{auth.SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
            return

        if path == "/api/auth/resend-verification":
            row = auth.get_user(user_id)
            if not row:
                self.send_json({"error": "пользователь не найден"}, 404)
                return
            if row["email_verified"]:
                self.send_json({"ok": True, "already_verified": True})
                return
            token = auth.issue_user_token(user_id, "verify", ttl_minutes=60 * 24 * 7)
            link = f"{self.base_url()}/?verify={token}"
            mail = mailer.send_email(
                row["email"], "Shadow AI: подтверждение почты",
                f"Подтвердите адрес (ссылка живёт 7 дней):\n{link}\n",
            )
            self.send_json({"ok": True, "dev_link": None if mail.get("sent") else link,
                            "smtp": mailer.smtp_configured()})
            return

        if path == "/api/auth/2fa/setup":
            secret = auth.start_totp_setup(user_id)
            email = (auth.get_user(user_id) or {})["email"]
            uri = f"otpauth://totp/ShadowAI:{email}?secret={secret}&issuer=ShadowAI&digits=6&period=30"
            self.send_json({"secret": secret, "otpauth": uri})
            return

        if path == "/api/auth/2fa/enable":
            if not auth.confirm_totp(user_id, body.get("code", "")):
                self.send_json({"error": "Неверный код подтверждения"}, 400)
                return
            self.send_json({"ok": True})
            return

        if path == "/api/auth/2fa/disable":
            if not auth.disable_totp(user_id, body.get("code", "")):
                self.send_json({"error": "Неверный код"}, 400)
                return
            self.send_json({"ok": True})
            return

        if path == "/api/workspaces":
            try:
                ws = auth.create_workspace(session["user"]["id"], body.get("name", "Команда"), plan=body.get("plan", "team"))
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            self.send_json({"workspace": ws})
            return

        # ---- приглашения
        if path == "/api/invites/accept":
            try:
                ws_id = auth.accept_invite(body.get("token", ""), session["user"]["id"])
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            self.send_json({"ok": True, "workspace_id": ws_id})
            return

        invite_match = re.match(r"^/api/workspaces/([^/]+)/invites$", path)
        if invite_match:
            ws_id = invite_match.group(1)
            role = auth.role_in(ws_id, session["user"]["id"])
            if not auth.can(role, "admin"):
                self.send_json({"error": "нужна роль admin", "code": "role_required"}, 403)
                return
            if not self.require_verified(session):
                return
            try:
                inv = auth.create_invite(
                    ws_id, body.get("email", ""), body.get("role", "member"),
                    session["user"]["id"], int(body.get("ttl_days", 7)),
                )
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return

            link = f"{self.base_url()}/?invite={inv['token']}"
            ws_row = db.one("SELECT name FROM workspaces WHERE id = ?", (ws_id,))
            mail = mailer.send_email(
                inv["email"], f"Shadow AI: приглашение в «{ws_row['name'] if ws_row else 'пространство'}»",
                f"Вас пригласили в пространство Shadow AI.\nСсылка (действует {inv['expires_in_days']} дней):\n{link}\n",
            )
            self.send_json({
                "invite": {"id": inv["id"], "email": inv["email"], "role": inv["role"]},
                "link": link,
                "email_sent": mail.get("sent", False),
            })
            return

        revoke_match = re.match(r"^/api/invites/([^/]+)/revoke$", path)
        if revoke_match:
            ws = self.active_workspace(session, minimum="admin")
            if not ws:
                return
            ok = auth.revoke_invite(revoke_match.group(1), ws["id"], session["user"]["id"])
            self.send_json({"ok": ok})
            return

        # ---- управление участниками
        member_match = re.match(r"^/api/workspaces/([^/]+)/members/([^/]+)/(role|remove)$", path)
        if member_match:
            ws_id, target_uid, action = member_match.groups()
            actor_role = auth.role_in(ws_id, user_id)
            if not auth.can(actor_role, "admin"):
                self.send_json({"error": "нужна роль admin", "code": "role_required"}, 403)
                return
            if not self.require_verified(session):
                return
            try:
                if action == "role":
                    auth.set_member_role(ws_id, target_uid, body.get("role", "member"), user_id)
                else:
                    auth.remove_member(ws_id, target_uid, user_id)
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            self.send_json({"ok": True})
            return

        # ---- импорт старых папок в пространство
        if path == "/api/recordings/import":
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            imported, skipped = [], []
            for item in unclaimed_sessions():
                try:
                    auth.claim_recording(ws["id"], item["id"], session["user"]["id"])
                    imported.append(item["id"])
                except ValueError:
                    skipped.append(item["id"])
            self.send_json({"imported": imported, "skipped": skipped})
            return

        # ---- регламенты, очередь, расписания
        if path == "/api/playbooks":
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            res = playbooks.create_playbook(ws["id"], body.get("name", "Регламент"), user_id,
                                            description=body.get("description", ""),
                                            tags=body.get("tags", ""))
            self.send_json({"playbook": res})
            return

        m_pb_run = re.match(r"^/api/playbooks/([^/]+)/run$", path)
        if m_pb_run:
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            pb = playbooks.get_playbook(ws["id"], m_pb_run.group(1))
            if not pb or not pb.get("latest"):
                self.send_json({"error": "у регламента нет версий"}, 400)
                return
            version = pb["latest"]
            params = body.get("params") or {}
            session_id = body.get("session_id") or version.get("source_session_id") or ""
            if not session_id:
                self.send_json({"error": "у версии нет исходной записи"}, 400)
                return

            if job_queue.is_busy():
                q = job_queue.enqueue(ws["id"], session_id, pb["id"], version["id"],
                                      params, created_by=user_id, source="manual")
                self.send_json({"queued": True, **q})
                return

            res = start_execute(
                session_id, int(body.get("max_steps", 20)), ws["id"],
                playbook_text=playbooks.substitute(version["content"], params),
                goal_override=playbooks.substitute(version.get("goal") or "", params),
                playbook_id=pb["id"], version_id=version["id"], params=params,
            )
            if res.get("error"):
                self.send_json({"error": res["error"]}, 400)
                return
            q = job_queue.enqueue(ws["id"], session_id, pb["id"], version["id"], params,
                                  created_by=user_id, source="manual")
            db.execute("UPDATE job_queue SET status = 'running', started_at = ?, run_id = ?, job_id = ? "
                       "WHERE id = ?", (now_iso(), res["run_id"], res["job_id"], q["id"]))
            self.send_json({"queued": False, "queue_id": q["id"], **res})
            return

        m_pb_defaults = re.match(r"^/api/playbooks/([^/]+)/defaults$", path)
        if m_pb_defaults:
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            version = playbooks.get_version(ws["id"], body.get("version_id", ""))
            if not version:
                self.send_json({"error": "версия не найдена"}, 404)
                return
            import json as _json

            db.execute("UPDATE playbook_versions SET params = ? WHERE id = ?",
                       (_json.dumps(body.get("params") or {}, ensure_ascii=False), version["id"]))
            self.send_json({"ok": True})
            return

        m_pb_ver = re.match(r"^/api/playbooks/([^/]+)/versions$", path)
        if m_pb_ver:
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            content = body.get("content", "")
            if not content.strip():
                self.send_json({"error": "пустой текст регламента"}, 400)
                return
            res = playbooks.add_version(ws["id"], m_pb_ver.group(1), content,
                                        goal=body.get("goal", ""), created_by=user_id,
                                        note=body.get("note", "вручную"))
            self.send_json({"version": res})
            return

        m_pb_session = re.match(r"^/api/playbooks/([^/]+)/from-session$", path)
        if m_pb_session:
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            sid = body.get("session_id", "")
            path_file = session_dir(sid) / "playbook.txt"
            if not path_file.exists():
                self.send_json({"error": "у сессии нет playbook"}, 400)
                return
            meta = {}
            try:
                meta = json.loads(read_text(session_dir(sid) / "metadata.json") or "{}")
            except json.JSONDecodeError:
                meta = {}
            res = playbooks.add_version(ws["id"], m_pb_session.group(1),
                                        read_text(path_file), goal=meta.get("goal", ""),
                                        source_session_id=sid, created_by=user_id,
                                        note="из демонстрации")
            self.send_json({"version": res})
            return

        m_pb_update = re.match(r"^/api/playbooks/([^/]+)/update$", path)
        if m_pb_update:
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            fields = {k: body[k] for k in ("name", "description", "tags", "status") if k in body}
            ok = playbooks.update_playbook(ws["id"], m_pb_update.group(1), **fields)
            self.send_json({"ok": ok})
            return

        m_pb_arch = re.match(r"^/api/playbooks/([^/]+)/archive$", path)
        if m_pb_arch:
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            value = now_iso() if body.get("archived", True) else None
            ok = playbooks.update_playbook(ws["id"], m_pb_arch.group(1), archived_at=value)
            self.send_json({"ok": ok, "archived": bool(value)})
            return

        m_pb_sched = re.match(r"^/api/playbooks/([^/]+)/schedules$", path)
        if m_pb_sched:
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            res = schedules.create(ws["id"], m_pb_sched.group(1),
                                   body.get("kind", "daily"), body.get("at_time", "09:00"),
                                   body.get("weekday"), body.get("params") or {}, user_id)
            self.send_json({"schedule": res})
            return

        m_sched = re.match(r"^/api/schedules/([^/]+)/(toggle|delete)$", path)
        if m_sched:
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            if m_sched.group(2) == "toggle":
                self.send_json(schedules.toggle(m_sched.group(1), ws["id"], bool(body.get("enabled", True))))
            else:
                self.send_json({"ok": schedules.delete(m_sched.group(1), ws["id"])})
            return

        m_q_cancel = re.match(r"^/api/queue/([^/]+)/cancel$", path)
        if m_q_cancel:
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            self.send_json({"ok": job_queue.cancel(m_q_cancel.group(1), ws["id"])})
            return

        # ---- переименование, архив, удаление сессий
        m_session = re.match(r"^/api/sessions/([^/]+)/(rename|archive|delete|goal)$", path)
        if m_session:
            sid, action = m_session.group(1), m_session.group(2)
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            if not AUTH_ENABLED:
                self.send_json({"error": "действие недоступно в локальном режиме"}, 400)
                return
            if not has_access(ws["id"], sid):
                self.send_json({"error": "сессия не найдена"}, 404)
                return
            try:
                if action == "rename":
                    self.send_json(auth.rename_recording(ws["id"], sid, body.get("title", ""), user_id))
                elif action == "goal":
                    self.send_json(auth.set_recording_goal(ws["id"], sid, body.get("goal", ""), user_id))
                elif action == "archive":
                    archived = bool(body.get("archived", True))
                    self.send_json(auth.set_archived(ws["id"], sid, archived, user_id))
                else:
                    purge = bool(body.get("purge", False))
                    ok = auth.delete_recording(ws["id"], sid, user_id)
                    if ok and purge:
                        shutil.rmtree(session_dir(sid), ignore_errors=True)
                    self.send_json({"ok": ok, "purged": purge})
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
            return

        # ---- задачи (нужна роль member и выше)
        if path.startswith("/api/jobs/") and path.endswith("/stop"):
            jid = path[len("/api/jobs/"):-len("/stop")].strip("/")
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            job = JOBS.get(jid)
            if job and job.get("workspace") != ws["id"]:
                self.send_json({"error": "forbidden"}, 403)
                return
            self.send_json(stop_job(jid))
            return

        if path == "/api/record/start":
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            self.send_json(start_recording(body.get("session_id", ""), ws["id"], session["user"]["id"]))
            return
        if path == "/api/record/stop":
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            self.send_json(stop_recording(body.get("session_id", ""), ws["id"]))
            return
        if path == "/api/generate":
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            self.send_json(start_generate(body.get("session_id", ""), body.get("goal", ""), ws["id"]))
            return
        if path == "/api/execute":
            ws = self.active_workspace(session, minimum="member")
            if not ws:
                return
            try:
                steps = int(body.get("max_steps", 20))
            except (TypeError, ValueError):
                steps = 20
            sid = body.get("session_id", "")

            if job_queue.is_busy():
                pb = playbooks.find_by_session(ws["id"], sid)
                version = playbooks.latest_version(ws["id"], pb["id"]) if pb else None
                q = job_queue.enqueue(ws["id"], sid, pb["id"] if pb else "",
                                      version["id"] if version else "", {}, created_by=user_id)
                self.send_json({"queued": True, **q})
                return

            self.send_json(start_execute(sid, steps, ws["id"]))
            return

        self.send_json({"error": "not found"}, 404)


def start_http_server(host: str = "127.0.0.1", port: int = 8765, auth_enabled: bool = True,
                      quiet: bool = False):
    """Подготовить окружение и вернуть готовый (но не запущенный) HTTP-сервер.

    Используется и CLI-режимом (main), и десктопной оболочкой (desktop.py).
    """
    global AUTH_ENABLED
    AUTH_ENABLED = auth_enabled

    for d in (JOBS_DIR, STATIC_DIR, DATA_DIR):
        d.mkdir(parents=True, exist_ok=True)
    moved = migrate_legacy_sessions()
    if moved:
        print(f"  sessions: перенесено из {LEGACY_DATA_DIR}: {moved}")
    db.init_db()
    job_queue.start_worker(run_from_queue)
    schedules.start_scheduler()

    httpd = ThreadingHTTPServer((host, port), Handler)
    if not quiet:
        print(f"Shadow AI prototype: http://{host}:{port}")
        print(f"  auth   : {'on' if AUTH_ENABLED else 'off (local mode)'}")
        print(f"  db     : {db.info()}")
        print(f"  vendor : {VENDOR_DIR}")
        print(f"  data   : {DATA_DIR}")
        print(f"  python : {PYTHON}")
    return httpd


def main() -> int:
    ap = argparse.ArgumentParser(description="Shadow AI local prototype server")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--auth", choices=["on", "off"], default="on",
                    help="on: вход по email/паролю; off: локальный режим без логина")
    args = ap.parse_args()

    httpd = start_http_server(args.host, args.port, auth_enabled=(args.auth == "on"))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        db.stop_embedded()
    return 0


if __name__ == "__main__":
    sys.exit(main())
