# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""
Abstract base class for LLM clients.
Defines the common API surface used by all callers (agentR2, grounder, instructor).
"""

import os
import base64
import io
from abc import ABC, abstractmethod
from typing import List, Union, Dict, Any

from PIL import Image


class BaseLLM(ABC):
    """
    Base class for all LLM clients.
    Concrete methods handle message construction.
    Subclasses implement get_completion().
    """

    def handle_image_input(self, image: Union[str, bytes, Image.Image]) -> str:
        """Encode image to base64 string. Handles file paths, bytes, or PIL Images."""
        if isinstance(image, str) and os.path.isfile(image):
            with open(image, "rb") as f:
                content = f.read()
            return base64.b64encode(content).decode("utf-8")
        elif isinstance(image, bytes):
            return base64.b64encode(image).decode("utf-8")
        elif isinstance(image, Image.Image):
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            buffer.seek(0)
            return base64.b64encode(buffer.read()).decode("utf-8")
        else:
            # Already base64 string
            return image


    @staticmethod
    def _image_mime(image) -> str:
        """[shadow-ai patch] MIME по фактическим байтам: DeepSeek отклоняет PNG под видом JPEG."""
        head = b""
        if isinstance(image, str) and os.path.isfile(image):
            with open(image, "rb") as f:
                head = f.read(8)
        elif isinstance(image, bytes):
            head = image[:8]
        if head.startswith(b"\x89PNG"):
            return "image/png"
        if head.startswith(b"GIF8"):
            return "image/gif"
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            return "image/webp"
        return "image/jpeg"

    def _prepare_image(self, image) -> bytes:
        """[shadow-ai patch] Сжать скриншот в JPEG: меньше payload, стабильный MIME."""
        from PIL import Image as _Image

        if isinstance(image, str):
            src = _Image.open(image)
        elif isinstance(image, bytes):
            src = _Image.open(io.BytesIO(image))
        elif isinstance(image, _Image.Image):
            src = image
        else:
            raw = base64.b64decode(image)
            src = _Image.open(io.BytesIO(raw))

        src = src.convert("RGB")
        width, height = src.size
        if width > 1600:
            src = src.resize((1600, max(1, int(height * 1600 / width))))
        buffer = io.BytesIO()
        src.save(buffer, format="JPEG", quality=85)
        return buffer.getvalue()

    def create_text_message(self, text: str) -> Dict[str, Any]:
        """Create text-only message."""
        return {
            "role": "user",
            "content": text
        }

    def create_text_image_message(self, text: str, images) -> Dict[str, Any]:
        """Create message with text and images."""
        content = [{"type": "text", "text": text}]

        image_list = images if isinstance(images, list) else [images]

        for img in image_list:
            payload = base64.b64encode(self._prepare_image(img)).decode("utf-8")
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{payload}"},
            })

        return {
            "role": "user",
            "content": content
        }

    @abstractmethod
    def get_completion(self, messages: List[Dict[str, Any]], timeout: float = 60, **kwargs) -> str:
        """
        Get completion from LLM.

        Args:
            messages: List of message dictionaries
            timeout: Timeout in seconds (default: 60)
            **kwargs: Additional arguments passed to the LLM

        Returns:
            Response string
        """
        ...
