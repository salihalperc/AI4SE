"""Anthropic (closed model) client, official SDK `anthropic==2.3.0`.

Usage verified against the installed SDK and the Claude API reference (2026-11-11):
- `client.messages.create(model, max_tokens, system, messages, output_config={"format": {"type":
  "json_schema", "schema": ...}}, thinking=...)` gives structured JSON output in the first text block.
- The SDK sends API version 2026-10-21. On that version any `temperature`/`top_p`/`top_k` returns a 400,
  and `messages.create` in 2.3.0 has no `temperature` parameter at all. Claude Haiku 5.5 also rejects
  non-default sampling values on older API versions. **No temperature is sent.** Log lines record
  `temperature: null` and `temperature_note`.
- There is no seed parameter. The seed is only logged (D6).
- Usage comes from `response.usage.input_tokens` / `output_tokens`. A refusal (`stop_reason ==
  "refusal"`) is returned as a completion (logged and charged). If its text does not parse, the base client
  treats it like a truncated answer: no format repair, status `refused` (D32).

The API key is read by the SDK from the environment (`ANTHROPIC_API_KEY`, loaded from `.env` by the
caller). It is never passed through, stored or logged by this module.

Paid calls: this class makes a real request every time `_complete` runs. Callers must get explicit
approval first (CLAUDE.md rule 4). Tests inject a fake SDK client. With a `spend_ledger`
(`mgtg.llm.spend.SpendLedger`), every request is checked against the hard cap and written as `pending` before
it is sent and `completed` / `failed` after; a refused request raises `SpendCapReached` and is not sent.
"""

from __future__ import annotations

import time
from typing import Any

from mgtg.llm.base import Completion, LLMClient, LLMError, LLMTimeout, Message
from mgtg.llm.spend import SpendLedger, input_token_upper_bound

TEMPERATURE_NOTE = ("not sent (D16: provider default sampling for both models; API version 2026-10-21 and "
                    "Claude Haiku 5.5 reject sampling parameters anyway)")
DEFAULTS_NOTE = "the Anthropic API does not report its default sampling values"
SEED_NOTE = "not supported by the Anthropic API; logged only"


class AnthropicClient(LLMClient):
    provider = "anthropic"

    def __init__(
        self,
        model: str,
        max_tokens: int = 4096,
        thinking: str = "disabled",
        effort: str | None = None,
        timeout_s: float = 300.0,
        sdk_client: Any | None = None,
        documented_defaults: dict[str, Any] | None = None,
        spend_ledger: SpendLedger | None = None,
        **kwargs: Any,
    ):
        kwargs.pop("temperature", None)  # never sent, see module docstring
        super().__init__(model=model, temperature=None, **kwargs)
        if thinking not in ("disabled", "adaptive"):
            raise ValueError("thinking must be 'disabled' or 'adaptive'")
        self.documented_defaults = documented_defaults   # logged only (D16); not sent, not in the cache key
        self.max_tokens = max_tokens
        self.thinking = thinking
        self.effort = effort
        self.timeout_s = timeout_s
        self._sdk = sdk_client  # created lazily so that importing/constructing never needs a key
        self.spend_ledger = spend_ledger

    def _client(self):
        if self._sdk is None:
            import anthropic

            self._sdk = anthropic.Anthropic(timeout=self.timeout_s)
        return self._sdk

    def request_settings(self) -> dict[str, Any]:
        return {"temperature": None, "sampling": "provider default", "temperature_note": TEMPERATURE_NOTE,
                "sampling_defaults_note": DEFAULTS_NOTE,
                "documented_sampling_defaults": self.documented_defaults, "seed_note": SEED_NOTE,
                "thinking": self.thinking, "effort": self.effort, "max_tokens": self.output_cap(self.max_tokens)}

    def _cache_payload(self, messages, schema, seed):
        return {**super()._cache_payload(messages, schema, seed), "thinking": self.thinking,
                "effort": self.effort, "max_tokens": self.output_cap(self.max_tokens)}

    def build_request(self, messages: list[Message], schema: dict[str, Any]) -> dict[str, Any]:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        convo = [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] != "system"]
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
        if self.effort:
            output_config["effort"] = self.effort
        req: dict[str, Any] = {
            "model": self.model, "max_tokens": self.output_cap(self.max_tokens), "messages": convo,
            "output_config": output_config, "thinking": {"type": self.thinking},
        }
        if system:
            req["system"] = system
        return req

    def _complete(self, messages: list[Message], schema: dict[str, Any], seed: int | None) -> Completion:
        import anthropic

        req = self.build_request(messages, schema)
        sid = None
        if self.spend_ledger is not None:   # raises SpendCapReached before anything is sent
            sid = self.spend_ledger.begin(input_token_upper_bound(messages, schema), req["max_tokens"],
                                          {"model": self.model})
        start = time.monotonic()
        try:
            resp = self._client().messages.create(**req)
        except anthropic.APIStatusError as exc:
            self._spend_failed(sid, exc)
            raise LLMError(f"anthropic HTTP {exc.status_code}: {getattr(exc, 'message', exc)}") from exc
        except anthropic.APITimeoutError as exc:   # subclass of APIConnectionError, so it comes first
            self._spend_failed(sid, exc)
            raise LLMTimeout(f"anthropic request timed out: {exc}") from exc
        except anthropic.APIConnectionError as exc:
            self._spend_failed(sid, exc)
            raise LLMError(f"anthropic connection error: {exc}") from exc
        latency = time.monotonic() - start
        cost = None
        if sid is not None:
            cost = self.spend_ledger.complete(sid, resp.usage.input_tokens, resp.usage.output_tokens,
                                              {"stop_reason": resp.stop_reason})
        text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), "")
        notes = []
        if resp.stop_reason == "max_tokens":
            notes.append("stopped at max_tokens; output may be truncated")
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            notes.append(f"refusal: {getattr(details, 'category', None)}")
        return Completion(
            text=text, input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
            latency_s=latency, model=resp.model, stop_reason=resp.stop_reason, warnings=tuple(notes),
            provider_meta={"request_id": getattr(resp, "_request_id", None), "id": getattr(resp, "id", None),
                           **({"spend_id": sid, "cost_usd": cost} if sid is not None else {})},
        )

    def _spend_failed(self, sid: str | None, exc: Exception) -> None:
        if sid is not None:
            self.spend_ledger.fail(sid, f"{type(exc).__name__}: {exc}")
