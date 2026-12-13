# Copyright (c) Shadow AI project.
#
# Пути для «замороженного» (PyInstaller) режима.
# Код и статика живут внутри бандла (read-only), а данные — рядом с exe
# или в %LOCALAPPDATA%\ShadowAI\appdata.

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))

# корень кода: в бандле — _MEIPASS, иначе папка проекта
CODE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else CODE_ROOT


def data_dir() -> Path:
    """Записываемая папка: desktop.json, db.url, jobs, сессии."""
    override = os.environ.get("SHADOW_DATA")
    if override:
        path = Path(override)
    elif FROZEN:
        path = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ShadowAI" / "appdata"
    else:
        path = CODE_ROOT / "web" / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path
