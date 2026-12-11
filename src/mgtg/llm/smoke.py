"""Smoke test of the LLM layer: one M1 suite request for one HumanEval task.

    python -m mgtg.llm.smoke --provider ollama --task HumanEval/0
    python -m mgtg.llm.smoke --provider anthropic --task HumanEval/0 --i-approve-paid-call

The paid provider refuses to run without --i-approve-paid-call (CLAUDE.md rule 4). Before the call it
prints the planned number of calls and a rough token estimate (characters / 4; the exact count is in the
log afterwards). Every call is logged to results/runs/<run_id>/llm_calls.jsonl. The cache is off by
default here, so the smoke test always reaches the model.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from mgtg.config import load_config
from mgtg.llm.base import LLMError, RunLogger
from mgtg.llm.dto import TestSuiteResponse
from mgtg.llm.factory import make_client
from mgtg.llm.prompts import SUITE_PROMPT, load_prompt
from mgtg.subjects.humaneval import workspace_dirname


def build_m1_messages(cfg, workspace: Path, entry_point: str, n_tests: int = 5) -> tuple[list[dict], object]:
    tpl = load_prompt(SUITE_PROMPT)
    msgs = tpl.render(
        allowed_imports=", ".join(cfg.validation.allowed_imports),
        entry_point=entry_point,
        code=(workspace / "solution.py").read_text(encoding="utf-8"),
        n_tests=str(n_tests),
    )
    return msgs, tpl


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--provider", choices=["ollama", "anthropic"], default="ollama")
    ap.add_argument("--task", default="HumanEval/0")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--i-approve-paid-call", action="store_true")
    ap.add_argument("--use-cache", action="store_true")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    base = args.config.resolve().parent
    ws = base / cfg.paths.workspaces / "humaneval" / workspace_dirname(args.task)
    meta = json.loads((ws / "meta.json").read_text(encoding="utf-8"))
    messages, tpl = build_m1_messages(cfg, ws, meta["entry_point"])

    which = "open" if args.provider == "ollama" else "closed"
    est_in = sum(len(m["content"]) for m in messages) // 4
    print(f"planned: up to {1 + 1} calls (1 + at most 1 format repair), ~{est_in} input tokens per call "
          f"(chars/4 estimate), model={getattr(cfg.models, which).model}")
    if which == "closed" and not args.i_approve_paid_call:
        print("refusing to call the paid API without --i-approve-paid-call")
        return 3

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"_smoke_{args.provider}"
    run_dir = base / cfg.paths.results / "runs" / run_id
    logger = RunLogger(run_dir)
    client = make_client(cfg, which, logger, base, use_cache=args.use_cache)
    try:
        result = client.generate(messages, TestSuiteResponse, seed=args.seed, purpose="smoke_m1_suite",
                                 prompt_name=tpl.name, prompt_sha256=tpl.sha256,
                                 context={"task_id": args.task})
    except LLMError as exc:
        print(f"LLM error: {exc}")
        return 2
    u = result.usage
    print(f"calls={u.n_calls} input_tokens={u.input_tokens} output_tokens={u.output_tokens} "
          f"latency_s={u.latency_s:.2f} parsed={'yes' if result.parsed else 'no'} error={result.error}")
    if result.parsed:
        for t in result.parsed.tests:
            print(f"  - {t.test_name}: {t.target_behavior}")
    print(f"log: {run_dir / 'llm_calls.jsonl'}")
    return 0 if result.parsed else 1


if __name__ == "__main__":
    sys.exit(main())
