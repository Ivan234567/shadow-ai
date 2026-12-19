"""Provider kinds, roles and small immutable value objects."""

from __future__ import annotations

from dataclasses import dataclass

PROVIDER_KINDS = {
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
        "requires_key": True,
        "suggested_models": ("deepseek-flash", "deepseek-chat"),
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
        "requires_key": True,
        "suggested_models": ("gpt-4o", "gpt-4o-mini"),
    },
    "anthropic": {
        "label": "Anthropic",
        "base_url": "https://api.anthropic.com",
        "api_key_env": "ANTHROPIC_API_KEY",
        "requires_key": True,
        "suggested_models": ("claude-sonnet-4-5", "claude-opus-4"),
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
        "requires_key": True,
        "suggested_models": (),
    },
    "openai_compatible": {
        "label": "OpenAI-совместимый",
        "base_url": "http://127.0.0.1:11434/v1",
        "api_key_env": "",
        "requires_key": False,
        "suggested_models": (),
    },
}

ROLE_DEFINITIONS = (
    {"id": "vision", "label": "Анализ записи (vision)"},
    {"id": "planner", "label": "Планирование"},
    {"id": "checker", "label": "Проверка"},
)
ROLE_IDS = tuple(role["id"] for role in ROLE_DEFINITIONS)

DEFAULT_PROFILE_ID = "deepseek-default"


def model_capabilities(kind: str, model: str) -> list[str]:
    """Best-effort capabilities from provider kind and model name.

    Capabilities are hints for role assignment; callers are still responsible
    for choosing a model that accepts the content they send.
    """
    name = (model or "").lower()
    if any(word in name for word in ("embed", "whisper", "tts", "dall-e", "moderation")):
        return []
    capabilities = ["text"]
    vision_markers = (
        "vision", "gpt-4o", "gpt-4.1", "gpt-5", "claude", "gemini",
        "pixtral", "llava", "omni", "qwen-vl", "qwen2-vl", "qwen2.5-vl",
        "qwen3-vl", "internvl",
    )
    if "flash" in name and kind == "deepseek":
        capabilities.append("vision")
    elif any(marker in name for marker in vision_markers):
        capabilities.append("vision")
    reasoning_markers = ("reasoner", "reasoning", "thinking", "qwq", "deepseek-v4-pro")
    if any(marker in name for marker in reasoning_markers) or (
        kind == "openai" and name.startswith(("o1", "o3", "o4"))
    ):
        capabilities.append("reasoning")
    return capabilities


@dataclass(frozen=True, slots=True)
class ProviderProfile:
    id: str
    label: str
    kind: str
    base_url: str
    default_model: str = ""

    def __post_init__(self) -> None:
        if self.kind not in PROVIDER_KINDS:
            raise ValueError(f"unknown provider kind: {self.kind}")


@dataclass(frozen=True, slots=True)
class ResolvedModel:
    profile: ProviderProfile
    model: str
    api_key: str


def default_profiles() -> tuple[ProviderProfile, ...]:
    return (
        ProviderProfile(
            id=DEFAULT_PROFILE_ID,
            label="DeepSeek",
            kind="deepseek",
            base_url="https://api.deepseek.com",
            default_model="deepseek-flash",
        ),
    )


def kind_public() -> list[dict[str, object]]:
    return [
        {
            "id": kind,
            "label": definition["label"],
            "base_url": definition["base_url"],
            "requires_key": definition["requires_key"],
            "suggested_models": list(definition["suggested_models"]),
        }
        for kind, definition in PROVIDER_KINDS.items()
    ]
