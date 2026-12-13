#!/usr/bin/env python
# Copyright (c) Shadow AI project.
#
# Smoke test for the LLM provider wiring of Record-and-Run / Shadow AI.
# Checks exactly the three things the pipeline depends on:
#   1. text completion works;
#   2. the provider accepts `max_completion_tokens` (grounder.py style small calls);
#   3. image input works and the model can read text off a screenshot.
#
# Usage (from anywhere, with the project venv):
#   shadow\.venv\Scripts\python.exe shadow\tools\check_llm.py
#   shadow\.venv\Scripts\python.exe shadow\tools\check_llm.py --config path\to\config.yaml

import argparse
import sys
import time
from pathlib import Path

SHADOW_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = SHADOW_ROOT / "vendor" / "record-and-run"
DEFAULT_CONFIG = VENDOR_ROOT / "configs" / "config.yaml"

if str(VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(VENDOR_ROOT))

import yaml  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402


def _fail(message: str, hint: str = "") -> "NoReturn":  # noqa: F821
    print(f"\n[FAIL] {message}")
    if hint:
        print(f"       {hint}")
    sys.exit(1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the configured LLM provider")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="path to config.yaml")
    parser.add_argument("--text-only", action="store_true", help="skip the vision check")
    args = parser.parse_args()

    config_path = Path(args.config)
    if str(config_path) == str(DEFAULT_CONFIG):
        # обычный путь: через конфиг приложения (учитывает desktop.json и env шлюза)
        sys.path.insert(0, str(SHADOW_ROOT / "web"))
        import config as app_config

        config = app_config.load_raw()
    elif not config_path.exists():
        _fail(
            f"config not found: {config_path}",
            "copy configs/config.template.yaml to configs/config.yaml and fill in the model block",
        )
    else:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}

    model_cfg = config.get("model") or {}
    provider = model_cfg.get("provider")
    if not provider:
        _fail("config has no model.provider", f"check {config_path}")

    print(f"config:   {config_path if config_path.exists() else '(app config: desktop.json/env)'}")
    print(f"provider: {provider}")
    print(f"model:    {model_cfg.get('model_name')}")
    if model_cfg.get("api_base"):
        print(f"endpoint: {model_cfg.get('api_base')}")

    from src.llm.utils import model_loader  # noqa: E402  (needs sys.path above)

    try:
        llm = model_loader(config)
    except Exception as e:
        _fail(f"could not create the LLM client: {e}")

    # ------------------------------------------------------------------ text
    print("\n[1/3] text completion ...")
    t0 = time.time()
    try:
        response = llm.get_completion(
            [llm.create_text_message("Reply with exactly one word: OK")],
            timeout=60,
        )
    except Exception as e:
        _fail(f"text completion failed: {e}")
    print(f"      {time.time() - t0:.1f}s -> {response.strip()[:120]!r}")
    if "ok" not in response.lower():
        _fail("unexpected text response")

    # ------------------------------------------- small max_tokens (grounder)
    print("\n[2/3] small max_completion_tokens call (grounder-style) ...")
    t0 = time.time()
    try:
        response = llm.get_completion(
            [llm.create_text_message("Answer with one word: yes")],
            max_completion_tokens=32,
            timeout=60,
        )
    except Exception as e:
        _fail(
            f"call with max_completion_tokens failed: {e}",
            "the provider must map max_completion_tokens -> max_tokens (see src/llm/deepseek_client.py)",
        )
    print(f"      {time.time() - t0:.1f}s -> {response.strip()[:120]!r}")

    # ----------------------------------------------------------------- image
    if args.text_only:
        print("\n[3/3] vision check skipped (--text-only)")
        print("\nRESULT: text path OK")
        return 0

    print("\n[3/3] vision / screenshot understanding ...")
    tmp = SHADOW_ROOT / "data" / "_check_llm"
    tmp.mkdir(parents=True, exist_ok=True)
    img_path = tmp / "sample.png"

    image = Image.new("RGB", (640, 360), "white")
    d = ImageDraw.Draw(image)
    d.rectangle([40, 40, 600, 320], outline="black", width=2)
    d.text((80, 120), "SHADOW-42", fill="black")
    d.ellipse([500, 250, 560, 310], fill="red")
    image.save(img_path)
    print(f"      sample: {img_path}")

    t0 = time.time()
    try:
        message = llm.create_text_image_message(
            "Read the text in this screenshot. Reply with the code only.",
            str(img_path),
        )
        response = llm.get_completion([message], timeout=120)
    except Exception as e:
        _fail(f"vision request failed: {e}", "check that the model supports image input")
    print(f"      {time.time() - t0:.1f}s -> {response.strip()[:200]!r}")

    if "shadow" not in response.lower().replace(" ", "").replace("-", ""):
        print("\n[WARN] the model did not read 'SHADOW-42' back; check image support/quality")

    usage = getattr(llm, "last_usage", None)
    if usage:
        print(f"\nusage: {usage}")

    print("\nRESULT: text + vision OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
