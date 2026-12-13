# Copyright (c) Shadow AI project.
#
# Загрузка конфигурации модели.
# Если configs/config.yaml нет (свежий клон — файл в .gitignore как потенциальный секрет),
# берём configs/config.template.yaml: там уже прописан DeepSeek и api_key: null (ключ из env).

from pathlib import Path
import json
import os

import paths as app_paths

WEB_DIR = app_paths.CODE_ROOT / "web"
SHADOW_DIR = app_paths.CODE_ROOT
VENDOR_DIR = SHADOW_DIR / "vendor" / "record-and-run"
CONFIG_DIR = VENDOR_DIR / "configs"
CONFIG_PATH = CONFIG_DIR / "config.yaml"
TEMPLATE_PATH = CONFIG_DIR / "config.template.yaml"
import paths as app_paths

DESKTOP_FILE = app_paths.data_dir() / "desktop.json"


def config_file() -> Path:
    return CONFIG_PATH if CONFIG_PATH.exists() else TEMPLATE_PATH


def desktop_settings() -> dict:
    """Настройки десктопной сборки: адрес шлюза и клиентский токен (без ключа DeepSeek)."""
    if not DESKTOP_FILE.exists():
        return {}
    try:
        return json.loads(DESKTOP_FILE.read_text(encoding="utf-8-sig")) or {}
    except (json.JSONDecodeError, OSError):
        return {}


def load_raw() -> dict:
    import yaml

    path = config_file()
    if path.exists():
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    else:
        cfg = {"model": {"provider": "gateway", "model_name": "deepseek-flash"}}

    ds = desktop_settings()
    base = os.environ.get("SHADOW_GATEWAY_URL") or ds.get("gateway_url")
    token = os.environ.get("SHADOW_GATEWAY_TOKEN") or ds.get("client_token")

    # в десктопе всегда ходим через шлюз: ключ DeepSeek клиенту недоступен
    if base and token:
        model_cfg = dict(cfg.get("model") or {})
        cfg["model"] = {
            **model_cfg,
            "provider": "gateway",
            "model_name": ds.get("model") or model_cfg.get("model_name") or "deepseek-flash",
            "api_base": base,
            "api_key": token,
        }
    return cfg
