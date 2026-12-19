"""Adapter used by the existing playbook instructor to call a configured role."""

from __future__ import annotations

import base64
import io
import os
from typing import Any

from PIL import Image

from .service import ProviderService


class ProviderLLM:
    """Minimal BaseLLM-compatible facade over a provider role assignment."""

    def __init__(self, service: ProviderService, role: str = "vision") -> None:
        self._service = service
        self._role = role
        chain = service.resolve_chain(role)
        resolved = chain[0]
        self.label = f"{resolved.profile.label} · {resolved.model}"
        if len(chain) > 1:
            self.label += " (+fallback)"
        self.last_usage: dict[str, Any] = {}

    @staticmethod
    def _prepare_image(image) -> bytes:
        if isinstance(image, (str, os.PathLike)):
            if os.path.isfile(image):
                source = Image.open(image)
            else:
                source = Image.open(io.BytesIO(base64.b64decode(str(image))))
        elif isinstance(image, bytes):
            source = Image.open(io.BytesIO(image))
        elif isinstance(image, Image.Image):
            source = image
        else:
            raw = base64.b64decode(image)
            source = Image.open(io.BytesIO(raw))
        source = source.convert("RGB")
        width, height = source.size
        if width > 1600:
            source = source.resize((1600, max(1, int(height * 1600 / width))))
        output = io.BytesIO()
        source.save(output, format="JPEG", quality=85)
        return output.getvalue()

    def create_text_message(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": text}

    def create_text_image_message(self, text: str, images) -> dict[str, Any]:
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        image_list = images if isinstance(images, list) else [images]
        for image in image_list:
            payload = base64.b64encode(self._prepare_image(image)).decode("utf-8")
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{payload}"},
            })
        return {"role": "user", "content": content}

    def get_completion(self, messages: list[dict[str, Any]], timeout: float = 60, **kwargs) -> str:
        max_tokens = kwargs.get("max_tokens") or kwargs.get("max_completion_tokens")
        try:
            max_tokens = int(max_tokens) if max_tokens else None
        except (TypeError, ValueError):
            max_tokens = None
        text, usage = self._service.complete(
            self._role, messages, timeout=timeout, max_tokens=max_tokens
        )
        self.last_usage = usage if isinstance(usage, dict) else {}
        return text
