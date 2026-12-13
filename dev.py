# Copyright (c) Shadow AI project.
#
# Режим разработки: окно + сервер отдельным процессом.
# Правите .py или index.html — сервер перезапускается сам, окно перезагружается само.
#
#   py -3.11 dev.py

import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
sys.path.insert(0, str(WEB))

import webview  # noqa: E402

import paths as app_paths  # noqa: E402
from desktop import free_port  # noqa: E402

WATCHED_DIRS = [
    WEB,
    ROOT / "vendor" / "record-and-run" / "src",
]
WATCHED_FILES = [WEB / "static" / "index.html"]


def snapshot() -> tuple:
    stamps = []
    for directory in WATCHED_DIRS:
        if directory.exists():
            for path in sorted(directory.rglob("*.py")):
                try:
                    stamps.append((str(path), path.stat().st_mtime_ns))
                except OSError:
                    continue
    for path in WATCHED_FILES:
        try:
            stamps.append((str(path), path.stat().st_mtime_ns))
        except OSError:
            continue
    override = app_paths.data_dir() / "web" / "index.html"
    if override.exists():
        stamps.append((str(override), override.stat().st_mtime_ns))
    return tuple(stamps)


def main() -> int:
    port = free_port()
    proc = {"p": None}

    def start_server():
        env = None
        proc["p"] = subprocess.Popen(
            [sys.executable, "-u", str(WEB / "server.py"), "--port", str(port), "--auth", "on"],
            cwd=str(ROOT), env=env,
        )

    def stop_server():
        p = proc.get("p")
        if not p:
            return
        try:
            p.terminate()
            p.wait(timeout=8)
        except Exception:  # noqa: BLE001
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass
        proc["p"] = None

    def watcher():
        last = snapshot()
        while True:
            time.sleep(0.8)
            current = snapshot()
            if current != last:
                last = current
                print("[dev] изменения — перезапуск сервера")
                stop_server()
                time.sleep(0.4)
                start_server()
                last = snapshot()

    start_server()
    time.sleep(1.2)

    threading.Thread(target=watcher, daemon=True, name="shadow-dev-watch").start()

    url = f"http://127.0.0.1:{port}/"
    print(f"dev: {url}")
    webview.create_window("Shadow AI (dev)", url, width=1440, height=900, min_size=(1100, 700))

    try:
        webview.start(private_mode=False, storage_path=str(app_paths.data_dir() / "webview"))
    finally:
        stop_server()
    return 0


if __name__ == "__main__":
    sys.exit(main())
