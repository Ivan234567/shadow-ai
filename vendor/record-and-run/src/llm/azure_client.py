# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""
Azure OpenAI client using the OpenAI SDK + DefaultAzureCredential.
"""

from typing import List, Dict, Any

from openai import OpenAI
from azure.identity import DefaultAzureCredential, get_bearer_token_provider

from src.llm.base import BaseLLM


class AzureOpenAIClient(BaseLLM):
    """
    LLM client for Azure OpenAI.

    Uses DefaultAzureCredential (az login or AZURE_OPENAI_API_KEY env var)
    with the standard OpenAI SDK.
    """

    def __init__(self, endpoint: str, deployment_name: str):
        token_provider = get_bearer_token_provider(
            DefaultAzureCredential(),
            "https://ai.azure.com/.default",
        )
        self.client = OpenAI(base_url=endpoint, api_key=token_provider)
        self.model = deployment_name

    def get_completion(self, messages: List[Dict[str, Any]], timeout: float = 60, **kwargs) -> str:
        """
        Get completion via the OpenAI SDK.

        Args:
            messages: List of message dictionaries
            timeout: Timeout in seconds
            **kwargs: Additional arguments (max_completion_tokens, etc.)
        """
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                timeout=timeout,
                **kwargs,
            )
            content = response.choices[0].message.content
            return content if content else ""
        except Exception as e:
            print(f"[ERROR] Azure LLM completion failed: {e}")
            raise
