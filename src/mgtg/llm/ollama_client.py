"""Ollama client over plain HTTP (POST /api/chat, non-streaming).

Request fields used (from the Ollama API docs, docs/api.md, checked 2026-11-11): `model`, `messages`,
`stream: false`, `format` (a JSON schema for structured output), and `options` with `temperature`, `seed`,
`num_ctx` and `num_predict`. Response fields used: `message.content`, `done_reason`, `prompt_eval_count`,
`eval_count`, `total_duration`, `load_duration`.

`num_ctx` is always sent explicitly (D12). If prompt + output tokens reach `ctx_warn_ratio * num_ctx`, or
generation stopped with done_reason "length", a warning is attached to the completion and logged.
"""

from __future__ import annotations

import time
import warnings
from typing import Any

import requests

from mgtg.llm.base import Completion, LLMClient, LLMError, Message


class OllamaClient(LLMClient):
    provider = "ollama"

    def __init__(
        self,
        model: str,
        temperature: float,
        base_url: str = "http://localhost:11434",
        num_ctx: int = 16384,
        ctx_warn_ratio: float = 0.9,
        num_predict: int | None = None,
        timeout_s: float = 300.0,
        session: requests.Session | None = None,
        **kwargs: Any,
    ):
        super().__init__(model=model, temperature=temperature, **kwargs)
        self.base_url = base_url.rstrip("/")
        self.num_ctx = num_ctx
        self.ctx_warn_ratio = ctx_warn_ratio
        self.num_predict = num_predict
        self.timeout_s = timeout_s
        self.session = session or requests.Session()

    def _options(self, seed: int | None) -> dict[str, Any]:
        opts: dict[str, Any] = {"temperature": self.temperature, "num_ctx": self.num_ctx}
        if seed is not None:
            opts["seed"] = seed
        if self.num_predict is not None:
            opts["num_predict"] = self.num_predict
        return opts

    def _cache_payload(self, messages, schema, seed):
        return {**super()._cache_payload(messages, schema, seed), "options": self._options(seed)}

    def request_settings(self) -> dict[str, Any]:
        return {"temperature": self.temperature, "num_ctx": self.num_ctx, "num_predict": self.num_predict}

    def _complete(self, messages: list[Message], schema: dict[str, Any], seed: int | None) -> Completion:
        body = {"model": self.model, "messages": messages, "stream": False, "format": schema,
                "options": self._options(seed)}
        start = time.monotonic()
        try:
            resp = self.session.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout_s)
        except requests.RequestException as exc:
            raise LLMError(f"ollama request failed: {type(exc).__name__}: {exc}") from exc
        latency = time.monotonic() - start
        if resp.status_code != 200:
            raise LLMError(f"ollama HTTP {resp.status_code}: {resp.text[:500]}")
        data = resp.json()
        text = (data.get("message") or {}).get("content", "")
        prompt_tokens = data.get("prompt_eval_count")
        output_tokens = data.get("eval_count")
        done_reason = data.get("done_reason")

        notes: list[str] = []
        used = (prompt_tokens or 0) + (output_tokens or 0)
        if used >= self.ctx_warn_ratio * self.num_ctx:
            notes.append(f"context near limit: {used} of num_ctx={self.num_ctx} tokens")
        if done_reason == "length":
            notes.append("generation stopped at the token limit (done_reason=length); output may be truncated")
        for n in notes:
            warnings.warn(f"[ollama {self.model}] {n}", RuntimeWarning, stacklevel=2)

        return Completion(
            text=text, input_tokens=prompt_tokens, output_tokens=output_tokens, latency_s=latency,
            model=data.get("model", self.model), stop_reason=done_reason, warnings=tuple(notes),
            provider_meta={k: data.get(k) for k in ("total_duration", "load_duration", "prompt_eval_duration",
                                                     "eval_duration", "created_at")},
        )
