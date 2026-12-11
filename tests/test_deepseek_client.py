#!/usr/bin/env python
# Copyright (c) Shadow AI project.
#
# Offline unit test for the DeepSeek provider patch (no API key, no network):
# it stubs the OpenAI SDK and asserts the request we would send to DeepSeek.
#
# Run:
#   shadow\.venv\Scripts\python.exe shadow\tests\test_deepseek_client.py

import os
import sys
import types
from pathlib import Path
from unittest.mock import patch

SHADOW_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = SHADOW_ROOT / "vendor" / "record-and-run"
if str(VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(VENDOR_ROOT))

# The real openai SDK is not needed to test our request shaping; if it is not
# installed, inject a placeholder module so the client can be imported offline.
try:  # noqa: SIM105
    import openai  # noqa: F401
except ModuleNotFoundError:
    _stub = types.ModuleType("openai")

    class _PlaceholderOpenAI:  # pragma: no cover
        def __init__(self, **kwargs):
            raise RuntimeError("openai SDK stub; tests replace this symbol")

    _stub.OpenAI = _PlaceholderOpenAI
    sys.modules["openai"] = _stub

import src.llm.deepseek_client as dc  # noqa: E402


class FakeResponse:
    def __init__(self, content="OK"):
        message = types.SimpleNamespace(content=content, reasoning_content=None)
        self.choices = [types.SimpleNamespace(message=message, finish_reason="stop")]
        self.usage = types.SimpleNamespace(model_dump=lambda: {"total_tokens": 42})


class FakeCompletions:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return FakeResponse()


class FakeChat:
    def __init__(self):
        self.completions = FakeCompletions()


class FakeOpenAI:
    """Stand-in for openai.OpenAI that records constructor and request arguments."""

    instances = []

    def __init__(self, **kwargs):
        self.init_kwargs = kwargs
        self.chat = FakeChat()
        FakeOpenAI.instances.append(self)


def make_client(**kwargs):
    FakeOpenAI.instances.clear()
    os.environ["DEEPSEEK_API_KEY"] = "sk-test"
    with patch.dict(dc.__dict__, {"OpenAI": FakeOpenAI}):
        client = dc.DeepSeekClient(**kwargs)
    return client, FakeOpenAI.instances[-1]


def check(name, condition, detail=""):
    status = "ok  " if condition else "FAIL"
    print(f"[{status}] {name}{(' -> ' + detail) if detail and not condition else ''}")
    return condition


def main() -> int:
    passed = True

    # 1. defaults: base_url, model, thinking disabled
    client, sdk = make_client()
    request = client.get_completion(
        [{"role": "user", "content": "hi"}],
        max_completion_tokens=100,
        timeout=30,
    )
    call = sdk.chat.completions.calls[-1]
    passed &= check("result passthrough", request == "OK", repr(request))
    passed &= check("base_url", sdk.init_kwargs["base_url"] == "https://api.deepseek.com",
                    str(sdk.init_kwargs.get("base_url")))
    passed &= check("model", call["model"] == "deepseek-flash", str(call.get("model")))
    passed &= check("max_completion_tokens -> max_tokens",
                    call.get("max_tokens") == 100 and "max_completion_tokens" not in call,
                    str(call))
    passed &= check("thinking disabled by default",
                    call.get("extra_body") == {"thinking": {"type": "disabled"}},
                    str(call.get("extra_body")))
    passed &= check("timeout forwarded", call.get("timeout") == 30, str(call.get("timeout")))
    passed &= check("usage captured", client.last_usage == {"total_tokens": 42}, str(client.last_usage))

    # 2. thinking enabled via constructor
    client, sdk = make_client(thinking=True, reasoning_effort="high")
    client.get_completion([{"role": "user", "content": "hi"}])
    call = sdk.chat.completions.calls[-1]
    passed &= check("thinking enabled",
                    call.get("extra_body") == {"thinking": {"type": "enabled"}},
                    str(call.get("extra_body")))
    passed &= check("reasoning_effort forwarded", call.get("reasoning_effort") == "high", str(call))

    # 3. per-call override beats constructor
    client.get_completion([{"role": "user", "content": "hi"}], thinking=False)
    call = sdk.chat.completions.calls[-1]
    passed &= check("per-call thinking override",
                    call.get("extra_body") == {"thinking": {"type": "disabled"}},
                    str(call.get("extra_body")))
    passed &= check("no reasoning_effort when thinking off", "reasoning_effort" not in call, str(call))

    # 4. api key: explicit wins over env
    FakeOpenAI.instances.clear()
    with patch.dict(dc.__dict__, {"OpenAI": FakeOpenAI}):
        dc.DeepSeekClient(api_key="sk-explicit")
    passed &= check("explicit key wins", FakeOpenAI.instances[-1].init_kwargs["api_key"] == "sk-explicit")

    # 5. missing key -> clear error
    saved = os.environ.pop("DEEPSEEK_API_KEY", None)
    try:
        with patch.dict(dc.__dict__, {"OpenAI": FakeOpenAI}):
            try:
                dc.DeepSeekClient()
                passed &= check("missing key raises", False, "no exception")
            except ValueError as e:
                passed &= check("missing key raises", "DEEPSEEK_API_KEY" in str(e), str(e))
    finally:
        if saved is not None:
            os.environ["DEEPSEEK_API_KEY"] = saved

    # 6. vision message shape (what the pipeline actually sends)
    client, sdk = make_client()
    tmp_png = SHADOW_ROOT / "data" / "_check_llm" / "unit.png"
    tmp_png.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image

    Image.new("RGB", (64, 32), "red").save(tmp_png)
    message = client.create_text_image_message("what colour?", str(tmp_png))
    content = message["content"]
    passed &= check("vision content blocks",
                    content[0]["type"] == "text" and content[1]["type"] == "image_url",
                    str(content[0]))
    passed &= check("vision data uri", content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    print("\n" + ("ALL CHECKS PASSED" if passed else "SOME CHECKS FAILED"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
