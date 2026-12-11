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
            b64_image = self.handle_image_input(img)
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"},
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
