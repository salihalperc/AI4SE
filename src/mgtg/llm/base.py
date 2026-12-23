"""Provider-independent LLM client: structured output, one format-repair re-prompt, cache, JSONL logging.

`LLMClient.generate(messages, response_model, ...)` returns an `LLMResult` holding the parsed Pydantic
object (or None), the raw text of every attempt, and usage summed over all attempts. Providers only
implement `_complete`.

Budget accounting (D1): every request sent to the model counts as one call, including the format-repair
re-prompt, so `LLMResult.n_calls` is what the generators charge against B. Cache hits replay a stored
completion. They are logged with `cached: true` and keep the original token counts, so metrics do not
depend on whether a run was replayed.

Logging (CLAUDE.md rule 7): each attempt writes one line to `<run_dir>/llm_calls.jsonl` with the prompt,
raw output, parsed DTO or error, tokens, latency and provider metadata. No credentials are ever logged.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from mgtg.llm.dto import wire_schema
from mgtg.llm.prompts import FORMAT_REPAIR_PROMPT, load_prompt

T = TypeVar("T", bound=BaseModel)
Message = dict[str, str]  # {"role": "system"|"user"|"assistant", "content": str}


@dataclass(frozen=True)
class Completion:
    """One raw model response as returned by a provider."""

    text: str
    input_tokens: int | None
    output_tokens: int | None
    latency_s: float
    model: str
    stop_reason: str | None = None
    warnings: tuple[str, ...] = ()
    provider_meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Usage:
    n_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0        # all attempts; a cache hit counts with its originally logged latency
    cached_latency_s: float = 0.0 # share of latency_s that came from cache hits (no time spent in this run)
    tokens_unknown: bool = False  # True if a provider did not report a count for some attempt
    n_cached: int = 0             # attempts replayed from the response cache (still counted as calls)
    n_warnings: int = 0           # attempts that carried a provider warning (e.g. near the context limit)
    n_truncated: int = 0          # attempts cut off at the output token limit
    n_timeouts: int = 0           # attempts that timed out (counted as calls, no tokens reported)
    n_refused: int = 0            # attempts that ended with stop reason `refusal` (D32)

    def add(self, c: Completion, cached: bool = False) -> None:
        self.n_calls += 1
        self.n_truncated += int(c.stop_reason in TRUNCATED_STOP_REASONS)
        self.n_timeouts += int(c.stop_reason == "timeout")
        self.n_refused += int(c.stop_reason in REFUSAL_STOP_REASONS)
        self.n_cached += int(cached)
        self.n_warnings += int(bool(c.warnings))
        self.latency_s += c.latency_s
        self.cached_latency_s += c.latency_s if cached else 0.0
        if c.input_tokens is None or c.output_tokens is None:
            self.tokens_unknown = True
        self.input_tokens += c.input_tokens or 0
        self.output_tokens += c.output_tokens or 0


@dataclass
class LLMResult(Generic[T]):
    parsed: T | None
    raw_texts: list[str]
    usage: Usage
    error: str | None = None   # last parse/validation error if parsed is None
    call_ids: list[str] = field(default_factory=list)
    truncated: bool = False    # D24: unparsed because the answer stopped at the output cap; no format repair sent
    refused: bool = False      # D32: unparsed because the model refused (stop reason `refusal`); no format repair

    @property
    def n_calls(self) -> int:
        return self.usage.n_calls


class LLMError(RuntimeError):
    """Transport or provider failure (not a malformed answer, which is reported in LLMResult.error)."""


class LLMTimeout(LLMError):
    """The request was sent but no answer arrived in time. `generate` turns this into a failed attempt
    that counts as a call (the model did work), instead of raising."""


TRUNCATED_STOP_REASONS = ("length", "max_tokens", "repeat_limit")   # repeat_limit: Ollama repetition abort (D39)
REFUSAL_STOP_REASONS = ("refusal",)   # D32: handled like truncation (no format repair)


class RunLogger:
    """Append-only JSONL writer for one run directory. Thread-safe."""

    def __init__(self, run_dir: str | Path):
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def log(self, stream: str, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock, open(self.run_dir / f"{stream}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


class ResponseCache:
    """On-disk cache of raw completions keyed by a hash of (provider, model, seed, request payload)."""

    def __init__(self, cache_dir: str | Path):
        self.dir = Path(cache_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def key(payload: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    def get(self, key: str) -> Completion | None:
        path = self.dir / f"{key}.json"
        if not path.exists():
            return None
        d = json.loads(path.read_text(encoding="utf-8"))
        d["warnings"] = tuple(d.get("warnings", ()))
        return Completion(**d)

    def put(self, key: str, completion: Completion) -> None:
        path = self.dir / f"{key}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(completion), ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


def _short_error(exc: Exception, limit: int = 1500) -> str:
    if isinstance(exc, ValidationError):
        parts = [f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in exc.errors()]
        msg = "; ".join(parts)
    else:
        msg = f"{type(exc).__name__}: {exc}"
    return msg[:limit]


class LLMClient(ABC):
    provider: str = "abstract"

    def __init__(
        self,
        model: str,
        temperature: float | None,
        logger: RunLogger | None = None,
        cache: ResponseCache | None = None,
        max_format_repairs: int = 1,
    ):
        self.model = model
        self.temperature = temperature
        self.logger = logger
        self.cache = cache
        self.max_format_repairs = max_format_repairs
        self._format_repair = load_prompt(FORMAT_REPAIR_PROMPT)
        self._request_cap: int | None = None   # D25: output cap of the request in progress (None = client default)

    # ------------------------------------------------------------------ provider hook
    @abstractmethod
    def _complete(self, messages: list[Message], schema: dict[str, Any], seed: int | None) -> Completion:
        """Send one request and return the raw completion. Raise LLMError on transport failure."""

    def _cache_payload(self, messages: list[Message], schema: dict[str, Any], seed: int | None) -> dict[str, Any]:
        """Everything that determines the response; subclasses add provider-specific options."""
        return {"provider": self.provider, "model": self.model, "temperature": self.temperature,
                "seed": seed, "messages": messages, "schema": schema}

    def request_settings(self) -> dict[str, Any]:
        """Settings recorded in every log line (subclasses extend)."""
        return {"temperature": self.temperature}

    # ------------------------------------------------------------------ public API
    def generate(
        self,
        messages: list[Message],
        response_model: type[T],
        *,
        seed: int | None = None,
        purpose: str = "",
        prompt_name: str = "",
        prompt_sha256: str = "",
        context: dict[str, Any] | None = None,
        max_format_repairs: int | None = None,
        max_output_tokens: int | None = None,
    ) -> LLMResult[T]:
        """`max_format_repairs` overrides the client default for this request (the generators lower it
        to 0 when only one call is left in the budget, so B is never exceeded). `max_output_tokens` (D25)
        overrides the client's default output cap for this request and its format repairs; it is part of
        the cache key and logged with every call."""
        if max_output_tokens is not None and max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")
        self._request_cap = max_output_tokens
        try:
            return self._generate(messages, response_model, seed=seed, purpose=purpose, prompt_name=prompt_name,
                                  prompt_sha256=prompt_sha256, context=context,
                                  max_format_repairs=max_format_repairs)
        finally:
            self._request_cap = None

    def output_cap(self, default: int | None) -> int | None:
        """Cap for the request in progress: the per-request value (D25) or the client's default."""
        return self._request_cap if self._request_cap is not None else default

    def _generate(self, messages, response_model, *, seed, purpose, prompt_name, prompt_sha256, context,
                  max_format_repairs) -> LLMResult[T]:
        repairs = self.max_format_repairs if max_format_repairs is None else max(0, max_format_repairs)
        schema = wire_schema(response_model)
        convo = list(messages)
        usage = Usage()
        raw_texts: list[str] = []
        call_ids: list[str] = []
        error: str | None = None

        for attempt in range(1, repairs + 2):
            payload = self._cache_payload(convo, schema, seed)
            key = self.cache.key(payload) if self.cache else None
            cached = self.cache.get(key) if (self.cache and key) else None
            timed_out = False
            if cached is not None:
                completion = cached
            else:
                start = time.monotonic()
                try:
                    completion = self._complete(convo, schema, seed)
                except LLMTimeout as exc:
                    timed_out = True
                    completion = Completion(text="", input_tokens=None, output_tokens=None,
                                            latency_s=time.monotonic() - start, model=self.model,
                                            stop_reason="timeout", warnings=(str(exc)[:300],))
            if self.cache and key and cached is None and not timed_out:
                self.cache.put(key, completion)
            usage.add(completion, cached=cached is not None)
            raw_texts.append(completion.text)

            parsed: T | None = None
            truncated = refused = False
            if timed_out:
                error = "request timed out"
            else:
                try:
                    parsed = response_model.model_validate_json(completion.text)
                    error = None
                except (ValidationError, ValueError) as exc:
                    error = _short_error(exc)
            truncated = parsed is None and completion.stop_reason in TRUNCATED_STOP_REASONS
            refused = parsed is None and completion.stop_reason in REFUSAL_STOP_REASONS
            if refused:
                error = (f"the model refused to answer (stop_reason={completion.stop_reason}"
                         f"{'; ' + '; '.join(completion.warnings) if completion.warnings else ''}); no format "
                         "repair is sent (D32). Parser said: " + (error or ""))[:1500]
            if truncated:
                error = (f"the answer was cut off at the output token limit (stop_reason={completion.stop_reason}); "
                         "no format repair is sent (D24). Parser said: " + (error or ""))[:1500]

            call_id = uuid.uuid4().hex
            call_ids.append(call_id)
            if self.logger:
                self.logger.log("llm_calls", {
                    "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                    "call_id": call_id,
                    "provider": self.provider,
                    "model": completion.model,
                    "purpose": purpose,
                    "attempt": attempt,
                    "kind": "initial" if attempt == 1 else "format_repair",
                    "prompt_name": prompt_name if attempt == 1 else self._format_repair.name,
                    "prompt_sha256": prompt_sha256 if attempt == 1 else self._format_repair.sha256,
                    "seed": seed,
                    **self.request_settings(),
                    "response_model": response_model.__name__,
                    "messages": convo,
                    "raw_output": completion.text,
                    "parsed": parsed.model_dump() if parsed is not None else None,
                    "parse_error": error,
                    "input_tokens": completion.input_tokens,
                    "output_tokens": completion.output_tokens,
                    "latency_s": round(completion.latency_s, 3),
                    "stop_reason": completion.stop_reason,
                    "truncated": truncated,
                    "refused": refused,
                    "warnings": list(completion.warnings),
                    "cached": cached is not None,
                    "provider_meta": completion.provider_meta,
                    "context": context or {},
                })
            if parsed is not None:
                return LLMResult(parsed=parsed, raw_texts=raw_texts, usage=usage, call_ids=call_ids)
            if timed_out:   # re-sending would most likely time out again
                break
            if truncated:   # D24: no format repair after the output cap; the caller moves on
                return LLMResult(parsed=None, raw_texts=raw_texts, usage=usage, error=error, call_ids=call_ids,
                                 truncated=True)
            if refused:     # D32: same as truncation: no format repair, the caller moves on
                return LLMResult(parsed=None, raw_texts=raw_texts, usage=usage, error=error, call_ids=call_ids,
                                 refused=True)
            if attempt <= repairs:
                convo = convo + [{"role": "assistant", "content": completion.text}] + \
                    self._format_repair.render(error=error or "")
        return LLMResult(parsed=None, raw_texts=raw_texts, usage=usage, error=error, call_ids=call_ids)
