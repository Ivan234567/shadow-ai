# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""
Model loader — creates LLM client from config.

Supports providers: azure, openai, anthropic, deepseek.
"""

# [shadow-ai patch] Provider clients are imported lazily inside model_loader():
# litellm / azure-identity are heavy and unnecessary for the DeepSeek provider.
# See shadow/vendor/PATCHES.md.


def model_loader(config):
    """
    Create an LLM client from config.

    Config format:
        model:
          provider: "azure"          # "azure", "openai", "anthropic"
          model_name: "gpt-5.4"     # deployment (azure) or model id
          api_base: "https://...openai.azure.com/openai/v1"  # azure endpoint

    Legacy format (still supported):
        model:
          model_name: "gpt"
          gpt_model:
            deployment: "gpt-5.2-low"
            endpoint: "https://..."
            api_version: "2025-01-01-preview"
    """
    model_cfg = config["model"]

    # Legacy format: has gpt_model sub-config
    if "gpt_model" in model_cfg:
        gpt = model_cfg["gpt_model"]
        deployment = gpt["deployment"]

        # Extract reasoning effort from deployment name (e.g. "gpt-5.2-low")
        if "gpt-5" in deployment and "-" in deployment:
            parts = deployment.split("-")
            if len(parts) > 2 and parts[-1] in ["minimal", "low", "medium", "high"]:
                deployment = "-".join(parts[:-1])

        return AzureOpenAIClient(
            endpoint=gpt["endpoint"],
            deployment_name=deployment,
        )

    # New format: provider-based
    provider = model_cfg["provider"]
    model_name = model_cfg["model_name"]

    if provider == "azure":
        # [shadow-ai patch] lazy import: azure-identity is only needed for Azure
        from src.llm.azure_client import AzureOpenAIClient

        return AzureOpenAIClient(
            endpoint=model_cfg["api_base"],
            deployment_name=model_name,
        )
    elif provider == "openai":
        # [shadow-ai patch] lazy import: litellm is heavy and not needed for DeepSeek
        from src.llm.litellm_client import LiteLLMClient

        return LiteLLMClient(
            model=model_name,
            api_key=model_cfg.get("api_key"),
        )
    elif provider == "anthropic":
        from src.llm.litellm_client import LiteLLMClient

        return LiteLLMClient(
            model=model_name,
            api_key=model_cfg.get("api_key"),
        )
    # [shadow-ai patch] DeepSeek – text + vision via OpenAI-compatible endpoint.
    elif provider == "deepseek":
        from src.llm.deepseek_client import DeepSeekClient

        return DeepSeekClient(
            api_key=model_cfg.get("api_key"),
            model=model_name,
            base_url=model_cfg.get("api_base"),
            thinking=model_cfg.get("thinking", False),
            reasoning_effort=model_cfg.get("reasoning_effort"),
        )
    # [shadow-ai patch] Shadow Gateway: ключ DeepSeek остаётся на шлюзе.
    elif provider == "gateway":
        from src.llm.gateway_client import GatewayClient

        return GatewayClient(
            base_url=model_cfg.get("api_base"),
            token=model_cfg.get("api_key"),
            model=model_name,
        )
    else:
        raise ValueError(f"Unknown provider: {provider}")
