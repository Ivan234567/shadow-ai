# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
#
# [shadow-ai patch] Added by Shadow AI on 2026-12-11 – native DeepSeek provider.
# See shadow/vendor/PATCHES.md for the patch log and removal/upstream-merge notes.

"""
DeepSeek LLM client (OpenAI-compatible Chat Completions).

Why this file exists: Record-and-Run talks to every model through the thin
BaseLLM interface, but the upstream loader only knew azure/openai/anthropic.
DeepSeek exposes an OpenAI-compatible endpoint, so a small client is enough.

Two transports, picked at import time:
  * official `openai` SDK (preferred, used when the package is installed);
  * raw HTTPS via `requests` when the SDK is missing (slow/offline installs).
Both send the same body, so behaviour does not depend on the transport.

Endpoint:     https://api.deepseek.com
Models:       deepseek-flash    (text + VISION)
              deepseek-v4-pro   (text only -- NOT usable here, the pipeline needs images)

Quirks handled here:
  * `max_completion_tokens` (used by src/actor/grounder.py) is not part of the
    DeepSeek schema -> mapped to `max_tokens`.
  * `thinking` must be sent at the top level of the JSON body; with the OpenAI
    SDK that means `extra_body={"thinking": {"type": "enabled"|"disabled"}}`.
  * Thinking mode is ON by default upstream and would swallow the tiny
    `max_tokens=100` grounding calls -> this client defaults to thinking OFF.
  * API key may come from the config or from the DEEPSEEK_API_KEY env var.
"""

import os
import time
from typing import Any, Dict, List, Optional

try:  # OpenAI SDK is optional: the raw-HTTP fallback below needs only requests.
    from openai import OpenAI
except ModuleNotFoundError:  # pragma: no cover - depends on the environment
    OpenAI = None

from src.llm.base import BaseLLM

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"


class DeepSeekClient(BaseLLM):
    """LLM client for the DeepSeek API (text + image input)."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = DEFAULT_MODEL,
        base_url: Optional[str] = None,
        thinking: Optional[bool] = False,
        reasoning_effort: Optional[str] = None,
        timeout: float = 120.0,
        max_retries: int = 3,
    ):
        api_key = api_key or os.environ.get("DEEPSEEK_API_KEY")
        if not api_key:
            raise ValueError(
                "DeepSeek API key is missing. Set it in configs/config.yaml "
                "(model.api_key) or export DEEPSEEK_API_KEY."
            )

        self.model = model or DEFAULT_MODEL
        self.base_url = base_url or os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL)
        self.thinking = thinking
        self.reasoning_effort = reasoning_effort
        self.last_usage: Optional[Dict[str, Any]] = None
        self.api_key = api_key

        if OpenAI is not None:
            self.transport = "openai-sdk"
            self.client = OpenAI(
                api_key=api_key,
                base_url=self.base_url,
                timeout=timeout,
                max_retries=max_retries,
            )
        else:
            # No SDK installed (e.g. offline install): talk to the REST endpoint directly.
            self.transport = "requests"
            self.client = None
            self.timeout = timeout
            self.max_retries = max_retries
            print("[INFO] openai SDK not found - using the raw HTTP transport for DeepSeek.")

    def _post_raw(
        self,
        params: Dict[str, Any],
        extra_body: Dict[str, Any],
        messages: List[Dict[str, Any]],
        timeout: float,
    ) -> Dict[str, Any]:
        """Call /chat/completions with requests (fallback when the SDK is absent)."""
        import requests

        body: Dict[str, Any] = {"model": self.model, "messages": messages}
        body.update(params)
        body.update(extra_body)  # thinking / reasoning_effort are top-level body fields

        url = f"{self.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        last_error: Optional[Exception] = None
        for attempt in range(max(1, self.max_retries)):
            try:
                r = requests.post(url, headers=headers, json=body, timeout=timeout)
                if r.status_code == 200:
                    return r.json()
                if r.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries - 1:
                    last_error = RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:600]}")
            except Exception as e:  # network errors
                last_error = e
                if attempt >= self.max_retries - 1:
                    break
                time.sleep(1.5 * (attempt + 1))

        raise RuntimeError(f"DeepSeek request failed: {last_error}")

    def get_completion(
        self,
        messages: List[Dict[str, Any]],
        timeout: float = 60,
        **kwargs,
    ) -> str:
        """
        Get a completion from DeepSeek.

        Args:
            messages: OpenAI-style message list (text and/or image_url blocks).
            timeout: Request timeout in seconds.
            **kwargs: Extra parameters; `max_completion_tokens` is translated to
                `max_tokens`, `thinking` (bool) overrides the configured mode.
        """
        params: Dict[str, Any] = dict(kwargs)

        # Upstream (grounder.py) asks for max_completion_tokens; DeepSeek has max_tokens.
        if "max_completion_tokens" in params:
            params.setdefault("max_tokens", params.pop("max_completion_tokens"))

        # Per-call thinking override > constructor default.
        thinking = params.pop("thinking", self.thinking)
        extra_body = dict(params.pop("extra_body", {}) or {})
        if thinking is not None:
            extra_body["thinking"] = {"type": "enabled" if thinking else "disabled"}

        if self.reasoning_effort and thinking is not False:
            params.setdefault("reasoning_effort", self.reasoning_effort)

        if extra_body:
            params["extra_body"] = extra_body

        params.pop("timeout", None)

        content: Optional[str] = None
        reasoning_content: Optional[str] = None
        finish_reason: Optional[str] = None

        if self.client is None:
            # ---- raw HTTP fallback (no openai SDK installed)
            try:
                data = self._post_raw(params, extra_body, messages, timeout)
            except Exception as e:
                print(f"[ERROR] DeepSeek completion failed: {e}")
                raise
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            content = message.get("content")
            reasoning_content = message.get("reasoning_content")
            finish_reason = choice.get("finish_reason")
            self.last_usage = data.get("usage")
        else:
            # ---- official SDK path
            if extra_body:
                params["extra_body"] = extra_body
            try:
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    timeout=timeout,
                    **params,
                )
            except Exception as e:
                print(f"[ERROR] DeepSeek completion failed: {e}")
                raise

            choice = response.choices[0]
            content = choice.message.content
            reasoning_content = getattr(choice.message, "reasoning_content", None)
            finish_reason = choice.finish_reason
            usage = getattr(response, "usage", None)
            self.last_usage = usage.model_dump() if usage is not None else None

        if not content and reasoning_content:
            # Thinking mode with a very small max_tokens: only CoT came back.
            print(
                "[WARN] DeepSeek returned reasoning_content without content "
                f"(finish_reason={finish_reason}). "
                "Disable thinking mode for small max_tokens calls."
            )

        return content if content else ""
