# Copyright (c) Shadow AI project.
#
# Шлюз к DeepSeek: ЕДИНСТВЕННОЕ место, где живёт API-ключ.
# Клиенты (десктоп, сервер) ходят сюда со своими токенами; ключ им недоступен.
#
# Запуск:
#   $env:DEEPSEEK_API_KEY="sk-..."          # ключ только в окружении шлюза
#   $env:GATEWAY_ADMIN_TOKEN="admin-..."    # токен администратора
#   py -3.11 gateway\server.py --port 8788
#
# API:
#   GET  /health
#   POST /v1/chat/completions              (Bearer: клиентский токен)
#   POST /admin/clients                    (Bearer: админ-токен) -> выдать токен
#   GET  /admin/clients
#   POST /admin/clients/<id>/revoke
#   GET  /admin/usage

import argparse
import hashlib
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
import requests
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("GATEWAY_DB") or (WEB_DIR / "data" / "gateway.db"))
UPSTREAM = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
ADMIN_TOKEN = os.environ.get("GATEWAY_ADMIN_TOKEN", "")
MODEL = os.environ.get("GATEWAY_MODEL", "deepseek-flash")

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id           TEXT PRIMARY KEY,
    name         TEXT,
    token_hash   TEXT NOT NULL UNIQUE,
    quota_tokens INTEGER NOT NULL DEFAULT 0,
    used_tokens  INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    revoked_at   TEXT,
    last_used_at TEXT
);
CREATE TABLE IF NOT EXISTS usage (
    id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    model TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    status TEXT,
    created_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def db() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(DB_PATH), timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        _local.conn = conn
    return conn


def init_db() -> None:
    db().executescript(SCHEMA)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_client(name: str, quota_tokens: int) -> dict:
    token = "sk-shadow-" + secrets.token_urlsafe(24)
    cid = secrets.token_hex(8)
    db().execute(
        "INSERT INTO clients (id, name, token_hash, quota_tokens, created_at) VALUES (?,?,?,?,?)",
        (cid, (name or "client")[:120], token_hash(token), int(quota_tokens or 0), _now()),
    )
    return {"id": cid, "name": name, "token": token, "quota_tokens": int(quota_tokens or 0)}


def find_client(token: str):
    return db().execute(
        "SELECT * FROM clients WHERE token_hash = ? AND revoked_at IS NULL", (token_hash(token),)
    ).fetchone()


def record_usage(client_id: str, usage: dict, status: str) -> None:
    db().execute(
        "INSERT INTO usage (id, client_id, model, prompt_tokens, completion_tokens, status, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (secrets.token_hex(8), client_id, MODEL,
         int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0),
         status, _now()),
    )
    total = int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
    if total:
        db().execute("UPDATE clients SET used_tokens = used_tokens + ?, last_used_at = ? WHERE id = ?",
                     (total, _now(), client_id))


class Handler(BaseHTTPRequestHandler):
    server_version = "ShadowGateway/0.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[gw %s] %s\n" % (self.log_date_time_string(), fmt % args))

    # ---------------------------------------------------------------- helpers
    def send_json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def bearer(self) -> str:
        header = self.headers.get("Authorization") or ""
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def is_admin(self) -> bool:
        return bool(ADMIN_TOKEN) and secrets.compare_digest(self.bearer(), ADMIN_TOKEN)

    # ------------------------------------------------------------------ routes
    def do_GET(self):
        path = self.path.split("?")[0]

        if path == "/health":
            self.send_json({"ok": True, "model": MODEL,
                            "key_present": bool(API_KEY),
                            "upstream": UPSTREAM})
            return

        if path == "/admin/clients":
            if not self.is_admin():
                self.send_json({"error": "admin token required"}, 401)
                return
            rows = db().execute(
                "SELECT id, name, quota_tokens, used_tokens, created_at, revoked_at, last_used_at "
                "FROM clients ORDER BY created_at DESC").fetchall()
            self.send_json({"clients": [dict(r) for r in rows]})
            return

        if path == "/admin/usage":
            if not self.is_admin():
                self.send_json({"error": "admin token required"}, 401)
                return
            rows = db().execute(
                "SELECT client_id, COUNT(*) AS requests, SUM(prompt_tokens) AS prompt_tokens, "
                "SUM(completion_tokens) AS completion_tokens FROM usage GROUP BY client_id").fetchall()
            self.send_json({"usage": [dict(r) for r in rows]})
            return

        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = self.path.split("?")[0]

        if path == "/admin/clients":
            if not self.is_admin():
                self.send_json({"error": "admin token required"}, 401)
                return
            body = self.read_json()
            client = create_client(body.get("name", "client"), body.get("quota_tokens", 0))
            self.send_json({"client": client}, 201)
            return

        if path.startswith("/admin/clients/") and path.endswith("/revoke"):
            if not self.is_admin():
                self.send_json({"error": "admin token required"}, 401)
                return
            cid = path[len("/admin/clients/"):-len("/revoke")]
            db().execute("UPDATE clients SET revoked_at = ? WHERE id = ?", (_now(), cid))
            self.send_json({"ok": True})
            return

        if path == "/v1/chat/completions":
            self.handle_completion()
            return

        self.send_json({"error": "not found"}, 404)

    # -------------------------------------------------------------- completion
    def handle_completion(self):
        token = self.bearer()
        client = find_client(token) if token else None
        if not client:
            self.send_json({"error": {"message": "invalid or revoked client token",
                                      "type": "authentication_error"}}, 401)
            return

        if client["quota_tokens"] and client["used_tokens"] >= client["quota_tokens"]:
            self.send_json({"error": {"message": "quota exceeded", "type": "quota_error"}}, 402)
            return

        if not API_KEY:
            self.send_json({"error": {"message": "gateway has no upstream key",
                                      "type": "configuration_error"}}, 500)
            return

        body = self.read_json()
        body["model"] = body.get("model") or MODEL

        try:
            upstream = requests.post(
                f"{UPSTREAM}/chat/completions",
                headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
                data=json.dumps(body).encode("utf-8"),
                timeout=120,
            )
        except Exception as e:  # noqa: BLE001
            record_usage(client["id"], {}, "network_error")
            self.send_json({"error": {"message": f"upstream unreachable: {e}"}}, 502)
            return

        try:
            data = upstream.json()
        except ValueError:
            data = {"error": {"message": upstream.text[:500]}}

        if upstream.status_code == 200:
            record_usage(client["id"], data.get("usage") or {}, "ok")
        else:
            record_usage(client["id"], {}, f"http_{upstream.status_code}")

        self.send_json(data, upstream.status_code)


def main() -> int:
    ap = argparse.ArgumentParser(description="Shadow AI gateway (holds the API key)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8788)
    args = ap.parse_args()

    if not API_KEY:
        print("WARN: DEEPSEEK_API_KEY не задан — шлюз не сможет проксировать запросы")
    if not ADMIN_TOKEN:
        print("WARN: GATEWAY_ADMIN_TOKEN не задан — админ-эндпоинты отключены")

    init_db()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Shadow gateway: http://{args.host}:{args.port}  upstream={UPSTREAM}  model={MODEL}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
