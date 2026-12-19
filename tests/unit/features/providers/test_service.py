import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shadow_ai.features.providers import ProviderError, ProviderService


class MemorySecretStore:
    def __init__(self):
        self.values = {}

    def get(self, profile_id):
        return self.values.get(profile_id)

    def set(self, profile_id, secret):
        if secret:
            self.values[profile_id] = secret
        else:
            self.values.pop(profile_id, None)

    def delete(self, profile_id):
        self.values.pop(profile_id, None)


class ProviderServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.secrets = MemorySecretStore()
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.temp.cleanup)

    def service(self):
        return ProviderService(self.root, secret_store=self.secrets)

    def make_profile(self, kind="openai_compatible", api_key="sk-secret-xyz"):
        return self.service().save_profile(
            profile_id=None,
            label="Тестовый провайдер",
            kind=kind,
            base_url="http://127.0.0.1:11434/v1",
            default_model="test-model",
            api_key=api_key,
        )

    def test_defaults_roles_and_env_key(self):
        service = self.service()
        cfg = service.public_config()
        self.assertEqual(cfg["profiles"][0]["id"], "deepseek-default")
        self.assertFalse(cfg["profiles"][0]["has_key"])
        self.assertTrue(all(cfg["roles"][role]["provider_id"] == "deepseek-default" for role in ("vision", "planner", "checker")))
        self.assertEqual(cfg["roles"]["vision"]["model"], "deepseek-flash")

        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "env-secret"}):
            cfg = self.service().public_config()
            self.assertTrue(cfg["profiles"][0]["has_key"])
            self.assertEqual(cfg["profiles"][0]["key_source"], "env")
            self.assertNotIn("env-secret", json.dumps(cfg))

    def test_profile_and_role_roundtrip_without_plaintext_key(self):
        service = self.service()
        saved = self.make_profile(kind="openai")
        self.assertTrue(saved["has_key"])
        self.assertEqual(saved["key_source"], "stored")
        self.assertNotIn("sk-secret-xyz", json.dumps(service.public_config()))
        self.assertNotIn("sk-secret-xyz", service.config_path.read_text(encoding="utf-8"))

        service.set_role("vision", saved["id"], "my-model")
        # role model falls back to profile.default_model
        service.set_role("planner", saved["id"], "")

        other_process = ProviderService(self.root, secret_store=self.secrets)
        resolved = other_process.resolve_role("vision")
        self.assertEqual(resolved.model, "my-model")
        self.assertEqual(resolved.api_key, "sk-secret-xyz")
        self.assertEqual(other_process.resolve_role("planner").model, "test-model")

        # editing without a new key keeps the old stored key
        other_process.save_profile(
            profile_id=saved["id"], label="Новое имя", kind="openai",
            base_url="https://api.openai.com/v1", default_model="my-model",
            api_key=None,
        )
        self.assertEqual(self.secrets.get(saved["id"]), "sk-secret-xyz")

    def test_delete_profile_clears_roles_and_key(self):
        service = self.service()
        saved = self.make_profile()
        service.set_role("vision", saved["id"], "test-model")
        service.delete_profile(saved["id"])
        self.assertIsNone(service.resolve_role("vision"))
        self.assertIsNone(self.secrets.get(saved["id"]))
        self.assertFalse(any(p["id"] == saved["id"] for p in service.public_config()["profiles"]))

    def test_default_profile_delete_is_forbidden(self):
        with self.assertRaises(ProviderError):
            self.service().delete_profile("deepseek-default")

    def test_missing_key_for_required_provider(self):
        service = self.service()
        saved = self.make_profile(kind="deepseek", api_key=None)
        self.assertFalse(saved["has_key"])
        service.set_role("vision", saved["id"], "deepseek-flash")
        with self.assertRaises(ProviderError):
            service.resolve_role("vision")

    def test_role_input_validation(self):
        service = self.service()
        with self.assertRaises(ProviderError):
            service.set_role("unknown", "deepseek-default", "x")
        with self.assertRaises(ProviderError):
            service.set_role("vision", "missing", "x")
        with self.assertRaises(ProviderError):
            service.save_profile(
                profile_id=None, label="bad", kind="nope",
                base_url="https://example.test", default_model="",
            )

    def test_capability_hints(self):
        from shadow_ai.features.providers import model_capabilities

        self.assertIn("vision", model_capabilities("deepseek", "deepseek-flash"))
        self.assertNotIn("vision", model_capabilities("deepseek", "deepseek-v4-pro"))
        self.assertIn("reasoning", model_capabilities("openai", "o3-mini"))
        self.assertEqual(model_capabilities("openai", "text-embedding-3-large"), [])

    @patch("shadow_ai.features.providers.service.client.complete")
    def test_role_fallback_on_provider_error(self, complete):
        service = self.service()
        primary = self.make_profile()
        fallback = service.save_profile(
            profile_id=None, label="Fallback", kind="openai_compatible",
            base_url="http://127.0.0.1:1/v1", default_model="fallback-model",
        )
        service.set_role(
            "vision", primary["id"], "test-model",
            fallbacks=[{"provider_id": fallback["id"], "model": "fallback-model"}],
        )
        self.assertEqual(service.public_config()["roles"]["vision"]["fallbacks"][0]["model"], "fallback-model")
        # An old-style set_role call without fallbacks keeps the saved chain.
        service.set_role("vision", primary["id"], "test-model")
        self.assertEqual(len(service.public_config()["roles"]["vision"]["fallbacks"]), 1)
        complete.side_effect = [ProviderError("401: bad key"), ("ok", {"total_tokens": 1})]
        text, usage = service.complete("vision", [{"role": "user", "content": "hi"}])
        self.assertEqual(text, "ok")
        self.assertEqual(usage["total_tokens"], 1)
        self.assertEqual([call.args[0].id for call in complete.call_args_list], [primary["id"], fallback["id"]])

    @patch("shadow_ai.features.providers.service.client.complete")
    def test_fallback_when_primary_key_missing_and_profile_delete_promotes(self, complete):
        service = self.service()
        primary = service.save_profile(
            profile_id=None, label="No key", kind="deepseek",
            base_url="https://api.deepseek.com", default_model="deepseek-flash",
        )
        fallback = service.save_profile(
            profile_id=None, label="Fallback", kind="openai_compatible",
            base_url="http://127.0.0.1:1/v1", default_model="test-model",
        )
        service.set_role(
            "vision", primary["id"], "deepseek-flash",
            fallbacks=[{"provider_id": fallback["id"], "model": "test-model"}],
        )
        self.assertEqual(len(service.resolve_chain("vision")), 1)
        self.assertEqual(service.resolve_chain("vision")[0].profile.id, fallback["id"])
        complete.return_value = ("ok", {})
        service.complete("vision", [{"role": "user", "content": "hi"}])
        self.assertEqual(complete.call_args.args[0].id, fallback["id"])

        service.delete_profile(primary["id"])
        self.assertEqual(service.public_config()["roles"]["vision"]["provider_id"], fallback["id"])
        self.assertEqual(service.public_config()["roles"]["vision"]["fallbacks"], [])
