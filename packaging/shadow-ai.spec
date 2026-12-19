# -*- mode: python ; coding: utf-8 -*-
# Сборка десктопного приложения Shadow AI (PyInstaller, onedir).
#
#   py -3.11 -m PyInstaller packaging\shadow-ai.spec --noconfirm --clean
#
# Особенности:
#   * код web/ и vendor/ кладётся как ДАННЫЕ (не в PYZ), чтобы работали
#     __file__-пути и sys.path.insert в раннерах;
#   * бинарники встроенного Postgres и psycopg собираются хуками;
#   * один exe обслуживает и UI, и раннеры (флаг --runner).

import os
import sys

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(os.getcwd()))

datas = []


def add_tree(src_dir, dest_prefix, skip=("__pycache__", "data", "jobs", ".git")):
    """Добавить каталог как данные (файлы, без служебных папок)."""
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = [d for d in dirs if d not in skip]
        for name in files:
            full = os.path.join(root, name)
            rel_dir = os.path.relpath(root, src_dir)
            dest = dest_prefix if rel_dir in ("", ".") else os.path.join(dest_prefix, rel_dir)
            datas.append((full, dest))


add_tree(os.path.join(ROOT, "web"), "web")
add_tree(os.path.join(ROOT, "vendor", "record-and-run", "src"), "vendor/record-and-run/src")
datas.append((os.path.join(ROOT, "vendor", "record-and-run", "configs", "config.template.yaml"),
              "vendor/record-and-run/configs"))

binaries = []
hiddenimports = [
    "webview", "webview.platforms.winforms",
    "psycopg", "psycopg_binary", "psutil",
    "PIL", "PIL.Image",
    "numpy", "cv2", "matplotlib", "matplotlib.backends.backend_agg",
    "pynput", "pynput.keyboard", "pynput.mouse",
    "pyautogui", "pyscreeze", "pymsgbox", "pytweening", "mouseinfo", "pygetwindow", "pyrect",
    "mss", "tqdm", "yaml", "click", "rich", "requests", "pyperclip", "openai",
    "uiautomation", "comtypes", "comtypes.client", "comtypes.automation", "comtypes.gen",
    # наши модули: в бандле импорт с диска недоступен, поэтому кладём в PYZ
    "paths", "config", "db", "auth", "mailer", "playbooks", "jobqueue", "runs",
    "schedules", "server",
    "runners", "runners.record", "runners.generate", "runners.execute",
]

from PyInstaller.utils.hooks import collect_submodules

hiddenimports += collect_submodules("src")
hiddenimports += collect_submodules("runners")
hiddenimports += collect_submodules("shadow_ai")

# psycopg — компилируемый, нужен полноценный сбор данных/бинарников.
pkg_datas, pkg_binaries, pkg_hidden = collect_all("psycopg")
datas += pkg_datas
binaries += pkg_binaries
hiddenimports += [h for h in pkg_hidden if h not in hiddenimports]

# Встроенный Postgres (pgserver) НЕ кладём через spec: его bin/*.dll конфликтуют
# с путями COLLECT. Копируется после сборки скриптом packaging\bundle-pg.ps1
# в dist\ShadowAI\_internal\pgserver.

a = Analysis(
    [os.path.join(ROOT, "desktop.py")],
    pathex=[ROOT, os.path.join(ROOT, "web"), os.path.join(ROOT, "src"), os.path.join(ROOT, "vendor", "record-and-run")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "pytest", "tkinter", "PyQt5", "PySide6", "notebook", "IPython",
        # посторонние тяжёлые пакеты из глобального окружения — приложению не нужны
        "pandas", "scipy", "sklearn", "numba", "llvmlite", "torch", "tensorflow",
        "yt_dlp", "gruut", "librosa", "soundfile", "moviepy", "imageio_ffmpeg",
        "bokeh", "dask", "distributed", "sympy", "statsmodels", "seaborn",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ShadowAI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=os.path.join(ROOT, "packaging", "icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ShadowAI",
)
