"""Small HTTP adapters for OpenAI-compatible providers and Anthropic."""

from __future__ import annotations

import json
from typing import Any

import requests

from .models import ProviderProfile


class ProviderError(RuntimeError):
    """A provider error safe to show locally; never contains an API key."""


def _redact(text: str, secret: str) -> str:
    if secret:
        text = text.replace(secret, "***")
    return text


def _detail(response: requests.Response, secret: str) -> str:
    text = ""
    try:
        data = response.json()
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                text = str(error.get("message") or error.get("code") or error)
            elif error:
                text = str(error)
            else:
                text = str(data.get("message") or data.get("detail") or data)
    except ValueError:
        text = response.text
    text = _redact(text, secret)
    return " ".join(text.split())[:500] or f"HTTP {response.status_code}"


def _request_json(
    method: str,
    url: str,
    *,
    api_key: str,
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float,
) -> dict[str, Any]:
    request_headers = dict(headers or {})
    if api_key and "Authorization" not in request_headers and "x-api-key" not in request_headers:
        request_headers["Authorization"] = f"Bearer {api_key}"
    try:
        response = requests.request(
            method,
            url,
            headers=request_headers,
            json=payload,
            timeout=timeout,
        )
    except requests.RequestException as error:
        raise ProviderError(f"Сетевая ошибка: {error.__class__.__name__}") from None
    if response.status_code >= 400:
        raise ProviderError(f"Провайдер вернул {response.status_code}: {_detail(response, api_key)}")
    try:
        data = response.json()
    except ValueError:
        raise ProviderError("Провайдер вернул не JSON") from None
    if not isinstance(data, dict):
        raise ProviderError("Провайдер вернул неожиданный JSON")
    return data


def _anthropic_base(base_url: str) -> str:
    base = base_url.rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


def _openai_base(base_url: str) -> str:
    return base_url.rstrip("/")


def list_models(profile: ProviderProfile, api_key: str, timeout: float = 20.0) -> list[str]:
    if profile.kind == "anthropic":
        url = _anthropic_base(profile.base_url) + "/models"
        headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    else:
        url = _openai_base(profile.base_url) + "/models"
        headers = {}
    data = _request_json("GET", url, api_key=api_key, headers=headers, timeout=timeout)
    rows = data.get("data") or data.get("models") or []
    models = sorted(
        {
            str(row.get("id") or row.get("name") or row)
            for row in rows
            if isinstance(row, dict) and (row.get("id") or row.get("name"))
        }
    )
    return models[:500]


def _data_url_parts(url: str) -> tuple[str, str] | None:
    if not url.startswith("data:") or "," not in url:
        return None
    header, data = url.split(",", 1)
    mime = header[5:].split(";", 1)[0] or "application/octet-stream"
    return mime, data


def _to_anthropic_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    system_parts: list[str] = []
    result: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role", "user")
        content = message.get("content", "")
        if role == "system":
            if isinstance(content, str):
                system_parts.append(content)
            continue
        blocks: list[dict[str, Any]] = []
        if isinstance(content, str):
            blocks.append({"type": "text", "text": content})
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    blocks.append({"type": "text", "text": str(part.get("text", ""))})
                elif part.get("type") == "image_url":
                    image = part.get("image_url")
                    url = image.get("url") if isinstance(image, dict) else image
                    if not isinstance(url, str):
                        continue
                    parts = _data_url_parts(url)
                    if parts is not None:
                        mime, data = parts
                        blocks.append({
                            "type": "image",
                            "source": {"type": "base64", "media_type": mime, "data": data},
                        })
                    elif url.startswith("http"):
                        blocks.append({"type": "image", "source": {"type": "url", "url": url}})
        result.append({"role": "assistant" if role == "assistant" else "user", "content": blocks})
    return result, "\n\n".join(system_parts)


def _openai_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", "")) for part in content if isinstance(part, dict)
        )
    return str(content or "")


def complete(
    profile: ProviderProfile,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    timeout: float = 120.0,
    max_tokens: int | None = None,
) -> tuple[str, dict[str, Any]]:
    if profile.kind == "anthropic":
        converted, system = _to_anthropic_messages(messages)
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens or 4096,
            "messages": converted,
        }
        if system:
            body["system"] = system
        data = _request_json(
            "POST",
            _anthropic_base(profile.base_url) + "/messages",
            api_key=api_key,
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            payload=body,
            timeout=timeout,
        )
        text = "\n".join(
            str(block.get("text", ""))
            for block in (data.get("content") or [])
            if isinstance(block, dict) and block.get("type") == "text"
        )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return text, usage

    body = {"model": model, "messages": messages}
    if profile.kind == "deepseek":
        # Match the existing Shadow AI DeepSeek client: Fast mode without
        # hidden reasoning unless a caller explicitly asks for it later.
        body["thinking"] = {"type": "disabled"}
    if max_tokens:
        body["max_tokens"] = max_tokens
    data = _request_json(
        "POST",
        _openai_base(profile.base_url) + "/chat/completions",
        api_key=api_key,
        payload=body,
        timeout=timeout,
    )
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise ProviderError("Провайдер не вернул ответ модели")
    message = choices[0].get("message") or {}
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    return _openai_text(message), usage


class ProviderClient:
    """Thin facade kept for callers that prefer a client object."""

    def __init__(self, profile: ProviderProfile, api_key: str) -> None:
        self.profile = profile
        self._api_key = api_key

    def list_models(self, timeout: float = 20.0) -> list[str]:
        return list_models(self.profile, self._api_key, timeout)

    def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        timeout: float = 120.0,
        max_tokens: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        return complete(
            self.profile,
            self._api_key,
            model,
            messages,
            timeout=timeout,
            max_tokens=max_tokens,
        )
