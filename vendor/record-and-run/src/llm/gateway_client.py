# Copyright (c) Shadow AI project.
#
# [shadow-ai patch] Клиент шлюза: ходит на НАШ шлюз, а не в DeepSeek напрямую.
# Ключ DeepSeek клиенту неизвестен — он живёт только на шлюзе.
# Аутентификация — клиентский токен (Bearer), выданный администратором шлюза.

import json
import os
from typing import Any, Dict, List, Optional

import requests

from src.llm.base import BaseLLM

DEFAULT_MODEL = "deepseek-flash"


class GatewayClient(BaseLLM):
    """OpenAI-совместимый клиент к Shadow Gateway (/v1/chat/completions)."""

    def __init__(self, base_url: str = "", token: str = "", model: str = DEFAULT_MODEL,
                 timeout: float = 120.0):
        self.base_url = (base_url or os.environ.get("SHADOW_GATEWAY_URL", "")).rstrip("/")
        self.token = token or os.environ.get("SHADOW_GATEWAY_TOKEN", "")
        if not self.base_url:
            raise ValueError("Не задан адрес шлюза (SHADOW_GATEWAY_URL или desktop.json)")
        if not self.token:
            raise ValueError("Не задан клиентский токен шлюза (SHADOW_GATEWAY_TOKEN)")
        self.model = model or DEFAULT_MODEL
        self.timeout = timeout
        self.last_usage: Optional[Dict[str, Any]] = None

    def get_completion(self, messages: List[Dict[str, Any]], timeout: float = 60, **kwargs) -> str:
        params: Dict[str, Any] = dict(kwargs)
        if "max_completion_tokens" in params:
            params.setdefault("max_tokens", params.pop("max_completion_tokens"))
        params.pop("timeout", None)
        params.pop("thinking", None)

        body = {"model": self.model, "messages": messages, **params}
        # Thinking по умолчанию выключен: grounding-вызовы идут с max_tokens=100,
        # и рассуждения съели бы весь лимит, вернув пустой content.
        body.setdefault("thinking", {"type": "disabled"})

        try:
            response = requests.post(
                f"{self.base_url}/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                timeout=timeout or self.timeout,
            )
        except Exception as e:  # noqa: BLE001
            print(f"[ERROR] gateway unreachable: {e}")
            raise

        if response.status_code != 200:
            try:
                data = response.json()
                message = (data.get("error") or {}).get("message") or data.get("error") or response.text[:300]
            except ValueError:
                message = response.text[:300]
            print(f"[ERROR] gateway {response.status_code}: {message}")
            raise RuntimeError(f"gateway {response.status_code}: {message}")

        data = response.json()
        self.last_usage = data.get("usage")
        choice = (data.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content")
        return content if content else ""
