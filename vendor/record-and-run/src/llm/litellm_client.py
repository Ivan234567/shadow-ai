# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""
LiteLLM-based LLM client.
Provides access to OpenAI and Anthropic via litellm.
"""

from typing import List, Dict, Any, Optional

import litellm

from src.llm.base import BaseLLM


class LiteLLMClient(BaseLLM):
    """
    LLM client using LiteLLM for multi-provider support.

    Model string format:
        OpenAI:    "gpt-4o", "gpt-5"
        Anthropic: "claude-opus-4", "claude-sonnet-4-5-20250929"
    """

    def __init__(
        self,
        model: str,
        api_key: Optional[str] = None,
    ):
        self.model = model
        self.api_key = api_key

    def get_completion(self, messages: List[Dict[str, Any]], timeout: float = 60, **kwargs) -> str:
        """
        Get completion via litellm.completion().

        Args:
            messages: List of message dictionaries
            timeout: Timeout in seconds
            **kwargs: Additional arguments (max_completion_tokens, etc.)
        """
        try:
            params = {
                "model": self.model,
                "messages": messages,
                "timeout": timeout,
                **kwargs,
            }

            if self.api_key:
                params["api_key"] = self.api_key

            response = litellm.completion(**params)
            content = response.choices[0].message.content
            return content if content else ""
        except Exception as e:
            print(f"[ERROR] LLM completion failed: {e}")
            raise
