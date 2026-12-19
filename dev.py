# Copyright (c) Shadow AI project.
#
# Быстрый режим разработки: окно + сервер отдельным процессом.
# Использует те же appdata/БД и профиль входа, что установленное приложение.
# Правите .py — сервер перезапускается сам; index.html — окно перезагружается само.
#
#   .\dev.cmd   (или: python dev.py)

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"

# Dev использует тот же appdata, что и установленное приложение. Это важно:
# так сохраняются вход, провайдеры, записи и база; пересборка не нужна.
_data_dir = Path(
    os.environ.get("SHADOW_DATA")
    or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ShadowAI" / "appdata"
)
os.environ["SHADOW_DATA"] = str(_data_dir)
os.environ["SHADOW_DEV"] = "1"
os.environ.setdefault("SHADOW_HUD", "1")

sys.path.insert(0, str(WEB))

import psutil  # noqa: E402
import webview  # noqa: E402

import paths as app_paths  # noqa: E402
from desktop import _DesktopBridge, free_port  # noqa: E402

WATCHED_DIRS = [
    WEB,
    ROOT / "src" / "shadow_ai",
    ROOT / "vendor" / "record-and-run" / "src",
]
WATCHED_FILES = [
    WEB / "static" / "index.html",
    WEB / "static" / "hud.html",
]


def _visible_windows(pid: int) -> list[int]:
    """Top-level visible Win32 windows of a process (for a graceful WM_CLOSE)."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found: list[int] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd, _lparam):
            process_id = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
            if process_id.value == pid and user32.IsWindowVisible(hwnd):
                found.append(int(hwnd))
            return True

        user32.EnumWindows(callback_type(callback), 0)
        return found
    except Exception:  # noqa: BLE001
        return []


def stop_installed_app() -> None:
    """Close the running release app so the dev server can use the same data."""
    lock = app_paths.data_dir() / "instance.json"
    try:
        info = json.loads(lock.read_text(encoding="utf-8"))
        pid = int(info.get("pid"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return
    if pid == os.getpid():
        return
    try:
        proc = psutil.Process(pid)
        if proc.name().lower() not in ("shadowai.exe", "python.exe", "pythonw.exe"):
            return
    except Exception:  # noqa: BLE001
        return
    print(f"[dev] закрываю запущенное приложение (pid {pid})…", flush=True)
    try:
        import ctypes
        for hwnd in _visible_windows(pid):
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        proc.wait(timeout=8)
    except Exception:  # noqa: BLE001
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass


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
    override_dir = app_paths.data_dir() / "web"
    if override_dir.exists():
        for path in sorted(override_dir.glob("*.html")):
            try:
                stamps.append((str(path), path.stat().st_mtime_ns))
            except OSError:
                continue
    return tuple(stamps)


def main() -> int:
    stop_installed_app()
    port = free_port()
    proc = {"p": None}

    def start_server():
        env = os.environ.copy()
        env["SHADOW_UI_PID"] = str(os.getpid())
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
                print("[dev] изменения — перезапуск сервера", flush=True)
                stop_server()
                time.sleep(0.4)
                start_server()
                last = snapshot()

    start_server()
    time.sleep(1.2)

    threading.Thread(target=watcher, daemon=True, name="shadow-dev-watch").start()

    url = f"http://127.0.0.1:{port}/"
    print(f"dev: {url}", flush=True)
    bridge = _DesktopBridge()
    main_window = webview.create_window(
        "Shadow AI (dev)", url, width=1440, height=900, min_size=(1100, 700), js_api=bridge
    )
    bridge._attach_main(main_window)
    if os.environ.get("SHADOW_HUD", "1") != "0":
        hud_window = webview.create_window(
            "Shadow AI HUD (dev)", url + "hud", width=500, height=130,
            resizable=False, frameless=True, easy_drag=True, on_top=True,
            focus=False, hidden=True, background_color="#0b0b0c", js_api=bridge,
        )
        bridge._attach_hud(hud_window)

    def _close_hud_with_main():
        try:
            if bridge._hud_window is not None:
                bridge._hud_window.destroy()
        except Exception:  # noqa: BLE001
            pass

    main_window.events.closed += _close_hud_with_main

    try:
        webview.start(private_mode=False, storage_path=str(app_paths.data_dir() / "webview"))
    finally:
        stop_server()
    return 0


if __name__ == "__main__":
    sys.exit(main())
