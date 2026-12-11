#!/usr/bin/env python
# Copyright (c) Shadow AI project.
#
# Minimal raw-HTTP probe for the DeepSeek API (no SDK, no venv needed):
# verifies key, model name and image input directly against
# https://api.deepseek.com/chat/completions.
#
# Requires: requests, pillow.  Key: DEEPSEEK_API_KEY env var.
#
#   py -3.11 shadow\tools\probe_deepseek_raw.py
#   py -3.11 shadow\tools\probe_deepseek_raw.py --model deepseek-flash --skip-vision

import argparse
import base64
import io
import json
import os
import sys
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw

API_URL = "https://api.deepseek.com/chat/completions"


def post(payload, api_key, timeout=120):
    t0 = time.time()
    r = requests.post(
        API_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        data=json.dumps(payload).encode("utf-8"),
        timeout=timeout,
    )
    elapsed = time.time() - t0
    if r.status_code != 200:
        print(f"[FAIL] HTTP {r.status_code} in {elapsed:.1f}s")
        print(r.text[:1200])
        sys.exit(1)
    return r.json(), elapsed


def sample_image() -> str:
    img = Image.new("RGB", (640, 360), "white")
    d = ImageDraw.Draw(img)
    d.rectangle([40, 40, 600, 320], outline="black", width=2)
    d.text((80, 120), "SHADOW-42", fill="black")
    d.ellipse([500, 250, 560, 310], fill="red")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="deepseek-flash")
    ap.add_argument("--skip-vision", action="store_true")
    args = ap.parse_args()

    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        print("[FAIL] DEEPSEEK_API_KEY is not set")
        return 2

    print(f"endpoint: {API_URL}")
    print(f"model:    {args.model}")
    print(f"api key:  {api_key[:6]}...{api_key[-4:]} (len={len(api_key)})")

    # 1. text only
    body = {
        "model": args.model,
        "messages": [{"role": "user", "content": "Reply with exactly one word: OK"}],
        "max_tokens": 16,
        "thinking": {"type": "disabled"},
    }
    data, elapsed = post(body, api_key)
    content = (data["choices"][0]["message"]["content"] or "").strip()
    print(f"\n[1/2] text  OK  {elapsed:.1f}s -> {content!r}")
    print(f"      usage: {json.dumps(data.get('usage', {}))}")

    if args.skip_vision:
        print("\n[2/2] vision skipped")
        return 0

    # 2. vision: read the code off the screenshot
    b64 = sample_image()
    body = {
        "model": args.model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": "Read the code written in this screenshot. Reply with the code only."},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }],
        "max_tokens": 48,
        "thinking": {"type": "disabled"},
    }
    data, elapsed = post(body, api_key)
    content = (data["choices"][0]["message"]["content"] or "").strip()
    print(f"\n[2/2] vision OK  {elapsed:.1f}s -> {content!r}")
    print(f"      usage: {json.dumps(data.get('usage', {}))}")

    ok = "shadow" in content.lower().replace(" ", "").replace("-", "")
    print("\nRESULT: " + ("text + vision OK" if ok else "vision answered, but the code was not read back verbatim"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
