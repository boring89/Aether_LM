"""The LLM fallback for images (M10): Qwen3.5 with its vision projector.

Used only when the cheap, on-device paths are not enough (no text in the image
and no confident label, or an explicit request to describe). Needs
llama-server started with ``--mmproj``; without it, ``available()`` is False
and the router says so instead of guessing.
"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

import requests

from .vision import PerceptionError


class VisionModel:
    def __init__(self, url: str | None = None, timeout: float = 120.0):
        from aether.config.settings import MODEL_URL

        self.url = url or MODEL_URL
        self.timeout = timeout
        self._supported: bool | None = None

    def available(self) -> bool:
        if self._supported is None:
            try:
                props = requests.get(self.url.split("/v1/")[0] + "/props", timeout=3).json()
                modalities = props.get("modalities") or {}
                self._supported = bool(modalities.get("vision"))
            except (requests.RequestException, ValueError):
                self._supported = False
        return self._supported

    def describe(self, image: str | Path, question: str = "Describe this image in one or two sentences.") -> str:
        if not self.available():
            raise PerceptionError("UNAVAILABLE", "the model server has no vision projector (--mmproj)")
        kind = mimetypes.guess_type(str(image))[0] or "image/png"
        data = base64.b64encode(Path(image).read_bytes()).decode("ascii")
        body = {
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:{kind};base64,{data}"}},
                {"type": "text", "text": question},
            ]}],
            "max_tokens": 200,
            "temperature": 0.2,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        try:
            reply = requests.post(self.url, json=body, timeout=self.timeout)
            reply.raise_for_status()
        except requests.RequestException as exc:
            raise PerceptionError("MODEL_FAILED", str(exc)) from exc
        return reply.json()["choices"][0]["message"]["content"].strip()

    def describe_many(self, images: list[str | Path], question: str, labels: list[str] | None = None,
                      max_tokens: int = 350) -> str:
        """M35: several frames of a video in one look, in time order, each after its label (e.g. "Frame 2, 4 s:").
        The small frames (448 px) cost a few hundred tokens each, so five fit in the context with room to spare."""
        if not self.available():
            raise PerceptionError("UNAVAILABLE", "the model server has no vision projector (--mmproj)")
        content = []
        for i, image in enumerate(images):
            kind = mimetypes.guess_type(str(image))[0] or "image/jpeg"
            data = base64.b64encode(Path(image).read_bytes()).decode("ascii")
            content += [{"type": "text", "text": (labels[i] if labels and i < len(labels) else f"Frame {i + 1}:")},
                        {"type": "image_url", "image_url": {"url": f"data:{kind};base64,{data}"}}]
        content.append({"type": "text", "text": question})
        body = {"messages": [{"role": "user", "content": content}], "max_tokens": max_tokens, "temperature": 0.2,
                "chat_template_kwargs": {"enable_thinking": False}}
        try:
            reply = requests.post(self.url, json=body, timeout=self.timeout)
            reply.raise_for_status()
        except requests.RequestException as exc:
            raise PerceptionError("MODEL_FAILED", str(exc)) from exc
        return reply.json()["choices"][0]["message"]["content"].strip()
