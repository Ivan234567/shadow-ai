import unittest
from types import SimpleNamespace

from PIL import Image

from shadow_ai.features.providers.runtime import ProviderLLM


class FakeService:
    def __init__(self):
        self.calls = []

    def resolve_role(self, role):
        return SimpleNamespace(
            profile=SimpleNamespace(label="Test"), model="test-model", api_key="test-key"
        )

    def resolve_chain(self, role):
        return [self.resolve_role(role)]

    def complete(self, role, messages, *, timeout=120.0, max_tokens=None):
        self.calls.append({"role": role, "messages": messages, "timeout": timeout, "max_tokens": max_tokens})
        return "готово", {"prompt_tokens": 3, "completion_tokens": 2}


class ProviderLLMTests(unittest.TestCase):
    def test_messages_and_completion(self):
        service = FakeService()
        llm = ProviderLLM(service, "vision")
        self.assertEqual(llm.label, "Test · test-model")
        text_message = llm.create_text_message("привет")
        self.assertEqual(text_message, {"role": "user", "content": "привет"})
        image_message = llm.create_text_image_message("экран", [Image.new("RGB", (2, 2), "red")])
        self.assertEqual(image_message["content"][1]["type"], "image_url")
        self.assertTrue(image_message["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        result = llm.get_completion([text_message], timeout=7, max_completion_tokens=100)
        self.assertEqual(result, "готово")
        self.assertEqual(service.calls[-1]["timeout"], 7)
        self.assertEqual(service.calls[-1]["max_tokens"], 100)
        self.assertEqual(llm.last_usage["prompt_tokens"], 3)
