# Copyright (c) Shadow AI project.
#
# Одноразовый перенос данных из старой SQLite (web/data/shadow.db) в Postgres.
# Идемпотентен: повторный запуск не создаёт дубликатов.
#
#   py -3.11 shadow\web\migrate_from_sqlite.py [--sqlite путь]

import argparse
import sqlite3
import sys
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(WEB_DIR))

import db  # noqa: E402

TABLES = [
    ("users", ["id", "email", "password_hash", "display_name", "email_verified", "status",
               "totp_secret", "totp_enabled", "created_at", "last_login_at"]),
    ("workspaces", ["id", "name", "slug", "plan", "owner_id", "created_at"]),
    ("memberships", ["user_id", "workspace_id", "role", "created_at"]),
    ("recordings", ["id", "workspace_id", "session_id", "title", "created_by", "created_at", "archived_at"]),
    ("audit_log", ["workspace_id", "user_id", "action", "target", "meta", "created_at"]),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", default=str(WEB_DIR / "data" / "shadow.db"))
    args = ap.parse_args()

    src_path = Path(args.sqlite)
    if not src_path.exists():
        print(f"SQLite не найден: {src_path}")
        return 1

    src = sqlite3.connect(str(src_path))
    src.row_factory = sqlite3.Row

    db.init_db()
    print(f"target: {db.info()}")

    total = 0
    for table, columns in TABLES:
        try:
            rows = src.execute(f"SELECT {', '.join(columns)} FROM {table}").fetchall()
        except sqlite3.OperationalError as e:
            print(f"  {table}: пропущено ({e})")
            continue

        placeholders = ",".join(["%s"] * len(columns))
        col_sql = ",".join(columns)
        conflict = " ON CONFLICT DO NOTHING" if table != "audit_log" else ""

        inserted = 0
        for row in rows:
            values = [row[c] for c in columns]
            try:
                db.execute(f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders}){conflict}", values)
                inserted += 1
            except Exception as e:  # noqa: BLE001
                print(f"  {table}: ошибка на строке {row[columns[0]]}: {e}")

        total += inserted
        print(f"  {table}: {inserted}/{len(rows)}")

    src.close()
    print(f"\nГотово, перенесено строк: {total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
