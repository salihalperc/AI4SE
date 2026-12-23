"""Ollama client over plain HTTP (POST /api/chat, non-streaming).

Request fields used (from the Ollama API docs, docs/api.md, checked 2026-11-11): `model`, `messages`,
`stream: false`, `format` (a JSON schema for structured output), and `options` with `temperature`, `seed`,
`num_ctx` and `num_predict`. Response fields used: `message.content`, `done_reason`, `prompt_eval_count`,
`eval_count`, `total_duration`, `load_duration`.

`temperature` is sent only if it is not None. With D16 it is None, so Ollama's runtime default sampling
applies. On the first request the client calls POST /api/show and logs the model's `parameters` (the
Modelfile settings). For qwen2.5-coder:7b they are empty, so the runtime defaults apply; the API does not
report their values.

`num_ctx` is always sent explicitly (D12). If prompt + output tokens reach `ctx_warn_ratio * num_ctx`, or
generation stopped with done_reason "length", a warning is attached to the completion and logged.

D39: when the model falls into a repetition loop, Ollama aborts with HTTP 500 "token repeat limit reached". That is
returned as a truncated completion (stop_reason "repeat_limit", empty text, token counts unknown, error body in
provider_meta). Every other HTTP error raises LLMError.
"""

from __future__ import annotations

import time
import warnings
from typing import Any

import requests

from mgtg.llm.base import Completion, LLMClient, LLMError, LLMTimeout, Message

REPEAT_LIMIT_ERROR = "token repeat limit reached"   # D39


class OllamaClient(LLMClient):
    provider = "ollama"

    def __init__(
        self,
        model: str,
        temperature: float | None,
        base_url: str = "http://localhost:11434",
        num_ctx: int = 16384,
        ctx_warn_ratio: float = 0.9,
        num_predict: int | None = None,
        timeout_s: float = 300.0,
        session: requests.Session | None = None,
        documented_defaults: dict[str, Any] | None = None,
        **kwargs: Any,
    ):
        super().__init__(model=model, temperature=temperature, **kwargs)
        self.base_url = base_url.rstrip("/")
        self.num_ctx = num_ctx
        self.ctx_warn_ratio = ctx_warn_ratio
        self.num_predict = num_predict
        self.timeout_s = timeout_s
        self.session = session or requests.Session()
        self.documented_defaults = documented_defaults   # logged only (D16); not sent, not in the cache key
        self._model_parameters: str | None = None
        self._model_parameters_fetched = False

    def _options(self, seed: int | None) -> dict[str, Any]:
        opts: dict[str, Any] = {"num_ctx": self.num_ctx}
        if self.temperature is not None:
            opts["temperature"] = self.temperature
        if seed is not None:
            opts["seed"] = seed
        cap = self.output_cap(self.num_predict)
        if cap is not None:
            opts["num_predict"] = cap
        return opts

    def _cache_payload(self, messages, schema, seed):
        return {**super()._cache_payload(messages, schema, seed), "options": self._options(seed)}

    def model_parameters(self) -> str:
        """Modelfile `parameters` as reported by POST /api/show (fetched once)."""
        if not self._model_parameters_fetched:
            self._model_parameters_fetched = True
            try:
                resp = self.session.post(f"{self.base_url}/api/show", json={"model": self.model},
                                         timeout=self.timeout_s)
                params = resp.json().get("parameters") if resp.status_code == 200 else None
                self._model_parameters = params if params else "none set in Modelfile (Ollama runtime defaults apply; values not reported by the API)"
            except (requests.RequestException, ValueError) as exc:
                self._model_parameters = f"unavailable ({type(exc).__name__})"
        return self._model_parameters or ""

    def request_settings(self) -> dict[str, Any]:
        return {"temperature": self.temperature,
                "sampling": "provider default" if self.temperature is None else "explicit",
                "model_parameters_api_show": self.model_parameters(),
                "documented_sampling_defaults": self.documented_defaults,
                "num_ctx": self.num_ctx, "num_predict": self.output_cap(self.num_predict)}

    def _complete(self, messages: list[Message], schema: dict[str, Any], seed: int | None) -> Completion:
        body = {"model": self.model, "messages": messages, "stream": False, "format": schema,
                "options": self._options(seed)}
        start = time.monotonic()
        try:
            resp = self.session.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout_s)
        except requests.ReadTimeout as exc:
            raise LLMTimeout(f"ollama request timed out after {self.timeout_s:.0f}s") from exc
        except requests.RequestException as exc:
            raise LLMError(f"ollama request failed: {type(exc).__name__}: {exc}") from exc
        latency = time.monotonic() - start
        if resp.status_code == 500 and REPEAT_LIMIT_ERROR in resp.text:   # D39: handled like a truncated answer
            note = f"generation aborted by Ollama (HTTP 500, {REPEAT_LIMIT_ERROR}); treated as truncated (D39)"
            warnings.warn(f"[ollama {self.model}] {note}", RuntimeWarning, stacklevel=2)
            return Completion(text="", input_tokens=None, output_tokens=None, latency_s=latency, model=self.model,
                              stop_reason="repeat_limit", warnings=(note,),
                              provider_meta={"http_status": resp.status_code, "error_body": resp.text})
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
