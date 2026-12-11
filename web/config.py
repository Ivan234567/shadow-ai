# Copyright (c) Shadow AI project.
#
# Загрузка конфигурации модели.
# Если configs/config.yaml нет (свежий клон — файл в .gitignore как потенциальный секрет),
# берём configs/config.template.yaml: там уже прописан DeepSeek и api_key: null (ключ из env).

from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parent.parent / "vendor" / "record-and-run"
CONFIG_DIR = VENDOR_DIR / "configs"
CONFIG_PATH = CONFIG_DIR / "config.yaml"
TEMPLATE_PATH = CONFIG_DIR / "config.template.yaml"


def config_file() -> Path:
    return CONFIG_PATH if CONFIG_PATH.exists() else TEMPLATE_PATH


def load_raw() -> dict:
    import yaml

    path = config_file()
    if not path.exists():
        return {"model": {"provider": "deepseek", "model_name": "deepseek-flash",
                          "api_base": "https://api.deepseek.com", "api_key": None}}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
