# Copyright (c) Shadow AI project.
#
# Слой БД: PostgreSQL.
#   * DATABASE_URL задан   -> используем его (прод/хостинг);
#   * не задан             -> поднимаем встроенный Postgres (pgserver) на данных в <shadow>/.pgdata
#                             и запоминаем DSN в web/data/db.url, чтобы им пользовались и другие процессы.
#
# Все запросы в коде написаны с плейсхолдером "?", адаптер переводит его в "%s".

import os
import subprocess
import threading
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent
SHADOW_DIR = WEB_DIR.parent
import paths as app_paths

DSN_FILE = app_paths.data_dir() / "db.url"

# ВАЖНО: каталог данных Postgres нельзя держать в OneDrive — синхронизация блокирует
# файлы и кластер падает на восстановлении. По умолчанию — локальный профиль.
_LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA") or Path.home())
_DEFAULT_PGDATA = _LOCALAPPDATA / "ShadowAI" / "pgdata"
PGDATA_DIR = Path(os.environ.get("SHADOW_PGDATA") or _DEFAULT_PGDATA)

# Лог postgres — рядом с каталогом данных, но НЕ внутри: иначе Windows держит файл
# открытым и восстановление после падения не может его перезаписать.
PGLOG = Path(os.environ.get("SHADOW_PGLOG") or (PGDATA_DIR.parent / "pg.log"))
PG_PORT = int(os.environ.get("SHADOW_PG_PORT", "5433"))

_local = threading.local()
_dsn = None
_lock = threading.Lock()
_started_here = False

SCHEMA = """
PRAGMA_MARKER_REMOVE;

CREATE TABLE IF NOT EXISTS users (
    id             TEXT PRIMARY KEY,
    email          TEXT NOT NULL UNIQUE,
    password_hash  TEXT NOT NULL,
    display_name   TEXT,
    email_verified INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'active',
    totp_secret    TEXT,
    totp_enabled   INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    last_login_at  TEXT
);

CREATE TABLE IF NOT EXISTS workspaces (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    slug       TEXT NOT NULL UNIQUE,
    plan       TEXT NOT NULL DEFAULT 'solo',
    owner_id   TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memberships (
    user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    role         TEXT NOT NULL DEFAULT 'member',
    created_at   TEXT NOT NULL,
    PRIMARY KEY (user_id, workspace_id)
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    id           TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash   TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    user_agent   TEXT,
    ip           TEXT,
    revoked_at   TEXT
);

CREATE TABLE IF NOT EXISTS recordings (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    session_id   TEXT NOT NULL UNIQUE,
    title        TEXT,
    goal         TEXT,
    created_by   TEXT,
    created_at   TEXT NOT NULL,
    archived_at  TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    session_id   TEXT NOT NULL,
    run_name     TEXT,
    goal         TEXT,
    status       TEXT NOT NULL DEFAULT 'running',
    max_steps    INTEGER,
    steps        INTEGER NOT NULL DEFAULT 0,
    model        TEXT,
    tokens_in    INTEGER NOT NULL DEFAULT 0,
    tokens_out   INTEGER NOT NULL DEFAULT 0,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    duration_ms  INTEGER,
    error        TEXT,
    playbook_id  TEXT,
    playbook_version_id TEXT,
    params       TEXT
);

CREATE TABLE IF NOT EXISTS playbooks (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    description  TEXT,
    tags         TEXT,
    status       TEXT NOT NULL DEFAULT 'published',
    created_by   TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    archived_at  TEXT
);

CREATE TABLE IF NOT EXISTS playbook_versions (
    id                TEXT PRIMARY KEY,
    playbook_id       TEXT NOT NULL REFERENCES playbooks(id) ON DELETE CASCADE,
    version           INTEGER NOT NULL,
    content           TEXT NOT NULL,
    goal              TEXT,
    params            TEXT,
    source_session_id TEXT,
    note              TEXT,
    created_by        TEXT,
    created_at        TEXT NOT NULL,
    UNIQUE (playbook_id, version)
);

CREATE TABLE IF NOT EXISTS job_queue (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    session_id   TEXT NOT NULL,
    playbook_id  TEXT,
    playbook_version_id TEXT,
    params       TEXT,
    status       TEXT NOT NULL DEFAULT 'queued',
    priority     INTEGER NOT NULL DEFAULT 0,
    source       TEXT NOT NULL DEFAULT 'manual',
    created_by   TEXT,
    created_at   TEXT NOT NULL,
    started_at   TEXT,
    finished_at  TEXT,
    run_id       TEXT,
    job_id       TEXT,
    error        TEXT
);

CREATE TABLE IF NOT EXISTS schedules (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    playbook_id  TEXT NOT NULL REFERENCES playbooks(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL DEFAULT 'daily',
    at_time      TEXT NOT NULL DEFAULT '09:00',
    weekday      INTEGER,
    params       TEXT,
    enabled      INTEGER NOT NULL DEFAULT 1,
    next_run_at  TEXT,
    last_run_id  TEXT,
    created_by   TEXT,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_steps (
    id              BIGSERIAL PRIMARY KEY,
    run_id          TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    idx             INTEGER NOT NULL,
    action_type     TEXT,
    action          TEXT,
    thought         TEXT,
    outcome         TEXT,
    screenshot_before TEXT,
    screenshot_after  TEXT,
    tokens_in       INTEGER NOT NULL DEFAULT 0,
    tokens_out      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invites (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    email        TEXT NOT NULL,
    role         TEXT NOT NULL,
    token_hash   TEXT NOT NULL UNIQUE,
    created_by   TEXT,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    accepted_at  TEXT
);

CREATE TABLE IF NOT EXISTS user_tokens (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at    TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id           BIGSERIAL PRIMARY KEY,
    workspace_id TEXT,
    user_id      TEXT,
    action       TEXT NOT NULL,
    target       TEXT,
    meta         TEXT,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS login_attempts (
    id         BIGSERIAL PRIMARY KEY,
    email      TEXT NOT NULL,
    ip         TEXT,
    ok         INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memberships_user ON memberships(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON auth_sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_audit_workspace ON audit_log(workspace_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_recordings_ws ON recordings(workspace_id);
CREATE INDEX IF NOT EXISTS idx_invites_ws ON invites(workspace_id);
CREATE INDEX IF NOT EXISTS idx_user_tokens_user ON user_tokens(user_id, kind);
CREATE INDEX IF NOT EXISTS idx_runs_ws ON runs(workspace_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_session ON runs(workspace_id, session_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_run_steps_run ON run_steps(run_id, idx);
CREATE INDEX IF NOT EXISTS idx_playbooks_ws ON playbooks(workspace_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_versions_pb ON playbook_versions(playbook_id, version DESC);
CREATE INDEX IF NOT EXISTS idx_queue_status ON job_queue(status, priority DESC, created_at);
CREATE INDEX IF NOT EXISTS idx_sched_next ON schedules(enabled, next_run_at);
"""


def _pgbin() -> Path:
    import importlib.util

    spec = importlib.util.find_spec("pgserver")
    if not spec or not spec.origin:
        raise RuntimeError("pgserver не установлен: pip install pgserver")
    return Path(spec.origin).parent / "pginstall" / "bin"


def _pg_ctl(*args, timeout=90, capture: bool = True) -> subprocess.CompletedProcess:
    cmd = [str(_pgbin() / "pg_ctl.exe"), *args]
    if capture:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    # ВАЖНО: postgres наследует stdout/stderr, поэтому с pipe родитель зависает.
    return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=timeout)


def _clean_stale_pid() -> None:
    pid_file = PGDATA_DIR / "postmaster.pid"
    if not pid_file.exists():
        return
    try:
        pid = int(pid_file.read_text(encoding="utf-8").splitlines()[0].strip())
    except (ValueError, IndexError, OSError):
        return
    try:
        import psutil

        if psutil.pid_exists(pid):
            return
    except Exception:  # noqa: BLE001
        return
    try:
        pid_file.unlink()
    except OSError:
        pass


def _ensure_cluster() -> None:
    PGDATA_DIR.mkdir(parents=True, exist_ok=True)
    if (PGDATA_DIR / "PG_VERSION").exists():
        return
    subprocess.run(
        [str(_pgbin() / "initdb.exe"), "-D", str(PGDATA_DIR),
         "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C"],
        capture_output=True, text=True, timeout=300, check=True,
    )


def _start_embedded() -> str:
    """Поднять Postgres на фиксированном порту. Лог — ВНЕ pgdata (иначе Windows блокирует файл)."""
    _ensure_cluster()
    _clean_stale_pid()

    # если уже работает — просто используем
    if _can_connect(_local_dsn()):
        _write_dsn(_local_dsn())
        return _local_dsn()

    global _started_here
    _pg_ctl("-D", str(PGDATA_DIR), "-l", str(PGLOG),
            "-o", f'-p {PG_PORT} -h 127.0.0.1', "-w", "-t", "60", "start", capture=False)
    _started_here = True

    dsn_str = _local_dsn()
    if not _can_connect(dsn_str):
        raise RuntimeError(f"Postgres не поднялся. Смотрите лог: {PGLOG}")
    _write_dsn(dsn_str)
    return dsn_str


def _local_dsn() -> str:
    return f"postgresql://postgres@127.0.0.1:{PG_PORT}/postgres"


def _write_dsn(value: str) -> None:
    DSN_FILE.parent.mkdir(parents=True, exist_ok=True)
    DSN_FILE.write_text(value, encoding="utf-8")


def stop_embedded() -> None:
    """Корректно остановить кластер (вызывается при выходе сервера)."""
    if not _started_here:
        return
    try:
        if (PGDATA_DIR / "postmaster.pid").exists():
            _pg_ctl("-D", str(PGDATA_DIR), "-m", "fast", "-w", "-t", "30", "stop")
    except Exception:  # noqa: BLE001
        pass


def dsn() -> str:
    global _dsn
    if _dsn:
        return _dsn
    with _lock:
        if _dsn:
            return _dsn

        env = os.environ.get("DATABASE_URL")
        if env:
            _dsn = env
            return _dsn

        if DSN_FILE.exists():
            candidate = DSN_FILE.read_text(encoding="utf-8").strip()
            if candidate and _can_connect(candidate):
                _dsn = candidate
                return _dsn

        _dsn = _start_embedded()
        return _dsn


def _can_connect(candidate: str) -> bool:
    try:
        import psycopg

        with psycopg.connect(candidate, connect_timeout=3) as conn:
            conn.execute("select 1")
        return True
    except Exception:  # noqa: BLE001
        return False


def get_db():
    """Соединение на поток."""
    conn = getattr(_local, "conn", None)
    if conn is not None and not conn.closed:
        return conn

    from psycopg.rows import dict_row

    conn = psycopg_connect(dsn(), row_factory=dict_row)
    _local.conn = conn
    return conn


def psycopg_connect(dsn_str: str, **kwargs):
    import psycopg

    kwargs.setdefault("autocommit", True)
    return psycopg.connect(dsn_str, **kwargs)


def _adapt(sql: str) -> str:
    return sql.replace("?", "%s")


def query(sql: str, params=()):
    return get_db().execute(_adapt(sql), params)


def one(sql: str, params=()):
    with get_db().cursor() as cur:
        cur.execute(_adapt(sql), params)
        return cur.fetchone()


def all_(sql: str, params=()):
    with get_db().cursor() as cur:
        cur.execute(_adapt(sql), params)
        return cur.fetchall()


def execute(sql: str, params=()):
    return get_db().execute(_adapt(sql), params)


def init_db() -> None:
    conn = get_db()
    statements = [s.strip() for s in SCHEMA.replace("PRAGMA_MARKER_REMOVE;", "").split(";") if s.strip()]
    for stmt in statements:
        conn.execute(stmt)
    _migrate()


def _migrate() -> None:
    conn = get_db()
    cols = {r["column_name"] for r in all_(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'users'")}
    if "totp_secret" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN totp_secret TEXT")
    if "totp_enabled" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0")

    rec_cols = {r["column_name"] for r in all_(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'recordings'")}
    if rec_cols and "archived_at" not in rec_cols:
        conn.execute("ALTER TABLE recordings ADD COLUMN archived_at TEXT")
    if rec_cols and "goal" not in rec_cols:
        conn.execute("ALTER TABLE recordings ADD COLUMN goal TEXT")

    run_cols = {r["column_name"] for r in all_(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'runs'")}
    for col in ("playbook_id", "playbook_version_id", "params"):
        if run_cols and col not in run_cols:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {col} TEXT")


def info() -> str:
    """Безопасное описание подключения для логов (без пароля)."""
    try:
        d = dsn()
        if "@" in d:
            tail = d.split("@", 1)[1]
            return f"postgres://***@{tail}"
        return d
    except Exception as e:  # noqa: BLE001
        return f"<unavailable: {e}>"
