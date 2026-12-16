"""Build LLM clients from config.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from mgtg.config import Config
from mgtg.llm.anthropic_client import AnthropicClient
from mgtg.llm.base import LLMClient, ResponseCache, RunLogger
from mgtg.llm.ollama_client import OllamaClient

Which = Literal["open", "closed"]


def documented_defaults(model_cfg) -> dict | None:
    d = model_cfg.documented_sampling_defaults
    return d.model_dump() if d else None


def make_client(cfg: Config, which: Which, logger: RunLogger | None, base_dir: Path,
                use_cache: bool = True, sdk_client=None, spend_ledger=None) -> LLMClient:
    cache = ResponseCache(base_dir / cfg.paths.cache / which) if use_cache else None
    if which == "open":
        m = cfg.models.open
        return OllamaClient(
            model=m.model, temperature=cfg.generation.temperature, base_url=m.base_url, num_ctx=m.num_ctx,
            ctx_warn_ratio=m.ctx_warn_ratio, num_predict=m.num_predict, timeout_s=cfg.timeouts_s.llm_request,
            logger=logger, cache=cache, documented_defaults=documented_defaults(m),
        )
    m = cfg.models.closed
    _load_dotenv(base_dir)
    return AnthropicClient(
        model=m.model, max_tokens=m.max_tokens, thinking=m.thinking, effort=m.effort,
        timeout_s=cfg.timeouts_s.llm_request, logger=logger, cache=cache, sdk_client=sdk_client,
        documented_defaults=documented_defaults(m), spend_ledger=spend_ledger,
    )


def api_key_present(base_dir: Path) -> bool:
    """True if ANTHROPIC_API_KEY is set (environment, or `.env` loaded here). The value is never returned."""
    import os

    _load_dotenv(base_dir)
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def _load_dotenv(base_dir: Path) -> None:
    """Load `.env` into the process environment for the SDK (never printed or logged)."""
    from dotenv import load_dotenv

    env = base_dir / ".env"
    if env.exists():
        load_dotenv(env, override=False)
