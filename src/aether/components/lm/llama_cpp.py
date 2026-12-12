"""llama-server backend via its OpenAI-compatible chat completions API.

Tool calling needs llama-server started with ``--jinja``.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import requests

from .base import ModelError, ModelReply, ToolCall


class LlamaCppModel:

    def __init__(self, url: str, timeout: float = 300.0, api_key: str | None = None, connect_timeout: float = 5.0,
                 **options: Any):
        self.url = url
        self.timeout = timeout
        # M37: a model on another machine answers only with its key; an unreachable one fails in seconds, not
        # after the whole read timeout, so the next model can take over
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.connect_timeout = connect_timeout
        #: extra request fields, e.g. temperature=0.7
        self.options = options

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> ModelReply:
        body: dict[str, Any] = {"messages": messages, **self.options}
        if tools:
            body["tools"] = tools

        try:
            response = requests.post(self.url, json=body, headers=self._headers,
                                     timeout=(self.connect_timeout, self.timeout))
        except requests.RequestException as exc:
            raise ModelError(f"cannot reach llama-server at {self.url} ({type(exc).__name__})") from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise ModelError(f"llama-server returned HTTP {response.status_code}") from exc

        if response.status_code == 401:
            raise ModelError(f"llama-server at {self.url} refused the key (HTTP 401)")
        if "error" in data:
            raise ModelError(str(data["error"]))

        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError(f"unexpected response: {data!r}") from exc

        reply = parse_message(message)
        stats = {key: data[key] for key in ("usage", "timings", "model") if key in data}
        return replace(reply, stats=stats) if stats else reply


def parse_message(message: dict) -> ModelReply:
    calls = []

    for index, call in enumerate(message.get("tool_calls") or []):
        function = call.get("function") or {}
        raw = function.get("arguments") or "{}"

        if isinstance(raw, dict):
            arguments: dict | None = raw
            raw = json.dumps(raw, ensure_ascii=False)
        else:
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            arguments = parsed if isinstance(parsed, dict) else None

        calls.append(ToolCall(call.get("id") or f"call_{index}", function.get("name", ""), arguments, raw))

    return ModelReply(message.get("content") or "", tuple(calls))
