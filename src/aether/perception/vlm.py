"""The LLM fallback for images (M10): Qwen3.5 with its vision projector.

Used only when the cheap, on-device paths are not enough (no text in the image
and no confident label, or an explicit request to describe). Needs
llama-server started with ``--mmproj``; without it, ``available()`` is False
and the router says so instead of guessing.
"""

from __future__ import annotations

import base64
import mimetypes
import time
from pathlib import Path

import requests

from .vision import PerceptionError


class VisionModel:
    """M37: the eyes follow the model. They ask the same servers as the language model, in the same order
    (``AETHER_MODEL_URL`` then ``AETHER_MODEL_FALLBACK_URLS``), with the key for one on another machine, and
    move to the next when one is away or refuses; "no eyes" is asked again after a minute, not kept for good."""

    recheck_after = 60.0

    def __init__(self, url: str | None = None, timeout: float = 120.0, clock=time.monotonic):
        from aether.config import settings

        self.urls = [url] if url else [settings.MODEL_URL, *settings.MODEL_FALLBACK_URLS]
        self.url = self.urls[0]
        self.timeout = timeout
        self.clock = clock
        self._supported: bool | None = None
        self._checked = 0.0

    @staticmethod
    def _headers(url: str) -> dict:
        from aether.config import settings

        key = None if settings.is_local_url(url) else settings.model_key()
        return {"Authorization": f"Bearer {key}"} if key else {}

    def available(self) -> bool:
        if self._supported is False and self.clock() - self._checked >= self.recheck_after:
            self._supported = None
        if self._supported is None:
            self._checked = self.clock()
            self._supported = False
            for url in self.urls:
                try:
                    props = requests.get(url.split("/v1/")[0] + "/props", headers=self._headers(url), timeout=3).json()
                except (requests.RequestException, ValueError):
                    continue
                if (props.get("modalities") or {}).get("vision"):
                    self._supported = True
                    break
        return self._supported

    def _ask(self, body: dict) -> str:
        """The first server that answers; a refused key, an error or an absent machine moves on to the next."""
        failure = None
        for url in self.urls:
            try:
                reply = requests.post(url, json=body, headers=self._headers(url),
                                      timeout=(5.0, self.timeout) if len(self.urls) > 1 else self.timeout)
                reply.raise_for_status()
                return reply.json()["choices"][0]["message"]["content"].strip()
            except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
                failure = exc
        raise PerceptionError("MODEL_FAILED", str(failure))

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
        return self._ask(body)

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
        return self._ask(body)
