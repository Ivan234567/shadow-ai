# Copyright (c) Shadow AI project.
#
# Десктопная оболочка: окно (WebView2) + локальный сервер внутри процесса.
# Ключ DeepSeek отсутствует: все запросы идут через Shadow Gateway.
#
# Обычный запуск:      py -3.11 desktop.py
# Запуск раннера:      ShadowAI.exe --runner execute ...   (используется сервером)
#
# Настройки шлюза: <data>/desktop.json  {"gateway_url": "...", "client_token": "sk-shadow-..."}
# где <data> = web\data (dev) или %LOCALAPPDATA%\ShadowAI\appdata (exe)

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
WEB = ROOT / "web"
sys.path.insert(0, str(WEB))

TITLE = "Shadow AI"


def _bootstrap() -> None:
    """Раннеры вызывают тот же exe с --runner: без GUI и без webview."""
    if len(sys.argv) > 2 and sys.argv[1] == "--runner":
        name = sys.argv[2]
        sys.argv = [name] + sys.argv[3:]
        import importlib

        module = importlib.import_module(f"runners.{name}")
        sys.exit(module.main())


_bootstrap()

import paths as app_paths  # noqa: E402
import config as app_config  # noqa: E402

LOCK_FILE = app_paths.data_dir() / "instance.json"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.7):
            return True
    except OSError:
        return False


def already_running() -> bool:
    """True, только если lock указывает на живой Shadow AI, а не на переиспользованный PID."""
    try:
        data = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
        pid = int(data.get("pid"))
        port = int(data.get("port") or 0)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False

    if pid == os.getpid():
        return False

    try:
        import psutil

        proc = psutil.Process(pid)
        if proc.name().lower() not in ("shadowai.exe", "python.exe", "pythonw.exe"):
            return False
    except Exception:  # noqa: BLE001
        return False

    # живой экземпляр обязан слушать свой порт
    return bool(port) and _port_open(port)


def claim_lock(port: int) -> None:
    try:
        LOCK_FILE.write_text(json.dumps({"pid": os.getpid(), "port": port}), encoding="utf-8")
    except OSError:
        pass


def release_lock() -> None:
    try:
        LOCK_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def main() -> int:
    import webview  # импорт после _bootstrap: раннерам GUI не нужен

    import db
    import server as app_server

    if already_running():
        print("Shadow AI уже запущен.")
        return 0

    settings = app_config.desktop_settings()
    if not (settings.get("gateway_url") and settings.get("client_token")):
        print("Внимание: не настроен шлюз. Создайте desktop.json в", app_paths.data_dir())

    port = free_port()
    claim_lock(port)

    httpd = app_server.start_http_server("127.0.0.1", port, auth_enabled=True)
    threading.Thread(target=httpd.serve_forever, daemon=True, name="shadow-http").start()

    url = f"http://127.0.0.1:{port}/"
    print(f"desktop: {url}")

    webview.create_window(TITLE, url, width=1440, height=900, min_size=(1100, 700))
    try:
        # private_mode=False + постоянный профиль: куки и localStorage переживают
        # перезапуск приложения, поэтому вход сохраняется.
        webview.start(private_mode=False, storage_path=str(app_paths.data_dir() / "webview"))
    finally:
        try:
            httpd.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            db.stop_embedded()
        except Exception:  # noqa: BLE001
            pass
        release_lock()
        time.sleep(0.3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
