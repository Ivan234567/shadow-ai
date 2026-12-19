import unittest
from unittest.mock import patch

from shadow_ai.features.providers import ProviderError
from shadow_ai.features.providers.client import complete, list_models
from shadow_ai.features.providers.models import ProviderProfile


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = str(self._payload)

    def json(self):
        return self._payload


def profile(kind="openai", base_url="https://api.openai.com/v1"):
    return ProviderProfile(id="test", label="Test", kind=kind, base_url=base_url, default_model="test-model")


class ProviderClientTests(unittest.TestCase):
    @patch("shadow_ai.features.providers.client.requests.request")
    def test_openai_compatible_list_models(self, request):
        request.return_value = FakeResponse(payload={"data": [{"id": "b"}, {"id": "a"}, {"id": "a"}]})
        models = list_models(profile(), "sk-key")
        self.assertEqual(models, ["a", "b"])
        args, kwargs = request.call_args
        self.assertEqual(args, ("GET", "https://api.openai.com/v1/models"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer sk-key")

    @patch("shadow_ai.features.providers.client.requests.request")
    def test_openai_compatible_complete(self, request):
        request.return_value = FakeResponse(payload={
            "choices": [{"message": {"content": "готово"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        })
        messages = [{"role": "user", "content": "привет"}]
        text, usage = complete(profile(), "sk-key", "test-model", messages, timeout=5, max_tokens=12)
        self.assertEqual(text, "готово")
        self.assertEqual(usage["prompt_tokens"], 3)
        args, kwargs = request.call_args
        self.assertEqual(args[1], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(kwargs["json"]["model"], "test-model")
        self.assertEqual(kwargs["json"]["messages"], messages)
        self.assertEqual(kwargs["json"]["max_tokens"], 12)
        self.assertEqual(kwargs["timeout"], 5)

    @patch("shadow_ai.features.providers.client.requests.request")
    def test_deepseek_disables_thinking_by_default(self, request):
        request.return_value = FakeResponse(payload={"choices": [{"message": {"content": "ok"}}]})
        complete(
            profile(kind="deepseek", base_url="https://api.deepseek.com"),
            "sk-key", "deepseek-flash", [{"role": "user", "content": "hi"}],
        )
        self.assertEqual(request.call_args.kwargs["json"]["thinking"], {"type": "disabled"})
        self.assertEqual(request.call_args.args[1], "https://api.deepseek.com/chat/completions")

    @patch("shadow_ai.features.providers.client.requests.request")
    def test_anthropic_message_conversion_and_headers(self, request):
        request.return_value = FakeResponse(payload={
            "content": [{"type": "text", "text": "готово"}],
            "usage": {"input_tokens": 4, "output_tokens": 2},
        })
        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "что на экране?"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
            ],
        }]
        text, usage = complete(
            profile(kind="anthropic", base_url="https://api.anthropic.com"),
            "sk-ant-key", "claude-test", messages, timeout=5,
        )
        self.assertEqual(text, "готово")
        self.assertEqual(usage["input_tokens"], 4)
        args, kwargs = request.call_args
        self.assertEqual(args[1], "https://api.anthropic.com/v1/messages")
        self.assertEqual(kwargs["headers"]["x-api-key"], "sk-ant-key")
        self.assertEqual(kwargs["headers"]["anthropic-version"], "2023-06-01")
        blocks = kwargs["json"]["messages"][0]["content"]
        self.assertEqual(blocks[1]["type"], "image")
        self.assertEqual(blocks[1]["source"]["type"], "base64")
        self.assertEqual(blocks[1]["source"]["data"], "AAAA")

    @patch("shadow_ai.features.providers.client.requests.request")
    def test_error_redacts_api_key(self, request):
        request.return_value = FakeResponse(
            status_code=401,
            payload={"error": {"message": "bad key sk-secret-xyz"}},
        )
        with self.assertRaises(ProviderError) as caught:
            list_models(profile(), "sk-secret-xyz")
        self.assertNotIn("sk-secret-xyz", str(caught.exception))
        self.assertIn("401", str(caught.exception))
