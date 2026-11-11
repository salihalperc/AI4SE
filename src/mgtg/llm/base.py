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
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from mgtg.llm.dto import wire_schema
from mgtg.llm.prompts import load_prompt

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
    latency_s: float = 0.0
    tokens_unknown: bool = False  # True if a provider did not report a count for some attempt

    def add(self, c: Completion) -> None:
        self.n_calls += 1
        self.latency_s += c.latency_s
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

    @property
    def n_calls(self) -> int:
        return self.usage.n_calls


class LLMError(RuntimeError):
    """Transport or provider failure (not a malformed answer, which is reported in LLMResult.error)."""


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
        self._format_repair = load_prompt("format_repair_v1")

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
    ) -> LLMResult[T]:
        schema = wire_schema(response_model)
        convo = list(messages)
        usage = Usage()
        raw_texts: list[str] = []
        call_ids: list[str] = []
        error: str | None = None

        for attempt in range(1, self.max_format_repairs + 2):
            payload = self._cache_payload(convo, schema, seed)
            key = self.cache.key(payload) if self.cache else None
            cached = self.cache.get(key) if (self.cache and key) else None
            completion = cached if cached is not None else self._complete(convo, schema, seed)
            if self.cache and key and cached is None:
                self.cache.put(key, completion)
            usage.add(completion)
            raw_texts.append(completion.text)

            parsed: T | None = None
            try:
                parsed = response_model.model_validate_json(completion.text)
                error = None
            except (ValidationError, ValueError) as exc:
                error = _short_error(exc)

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
                    "warnings": list(completion.warnings),
                    "cached": cached is not None,
                    "provider_meta": completion.provider_meta,
                    "context": context or {},
                })
            if parsed is not None:
                return LLMResult(parsed=parsed, raw_texts=raw_texts, usage=usage, call_ids=call_ids)
            if attempt <= self.max_format_repairs:
                convo = convo + [{"role": "assistant", "content": completion.text}] + \
                    self._format_repair.render(error=error or "")
        return LLMResult(parsed=None, raw_texts=raw_texts, usage=usage, error=error, call_ids=call_ids)
