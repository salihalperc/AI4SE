"""Spending control for the paid (closed) model: prices, a hard cap and a crash-safe spend ledger.

Ledger (`<out>/spend.jsonl`, append-only, one JSON object per line):
- `pending`   written *before* a paid request is sent: its worst-case cost (input upper bound + output cap);
- `completed` written after the answer arrived: the tokens the API reported and their cost;
- `failed`    written when the request raised (HTTP error, timeout, connection error).
- `refused`   written when a request was not sent because it could exceed the cap.

Spend = actual cost of every completed request + worst-case cost of every request that was sent but has no
`completed` line (interrupted mid-flight, or failed: whether those were billed is unknown, so they count in
full). Before each request the ledger checks spend + this request's worst case <= `max_cost_usd`; if not, it
raises `SpendCapReached` and nothing is sent. The cap therefore holds even if every request uses its whole
output cap, and the ledger survives a kill at any point (each line is flushed before the next step).

Input upper bound: tokens <= UTF-8 bytes of the prompt text and schema (byte-level BPE: every token covers
at least one byte) plus a fixed allowance for message framing and the structured-output instructions the API
adds (`INPUT_OVERHEAD_TOKENS`).
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

INPUT_OVERHEAD_TOKENS = 2000


class SpendCapReached(RuntimeError):
    """A paid request was refused because it could push the logged spend above the cap. Not an LLMError:
    callers must stop the run (finished cells are kept), not treat it as a failed answer."""


def request_cost_usd(price, input_tokens: int, output_tokens: int) -> float:
    """Cost of one request in USD from per-million-token prices (`config.Price`), with the long-context tier
    (both rates switch when the prompt exceeds the threshold)."""
    if isinstance(price.input, str) or isinstance(price.output, str):
        raise ValueError("prices are TBD in config.yaml; a paid run needs them")
    rin, rout = price.input, price.output
    if price.long_context_threshold_tokens is not None and input_tokens > price.long_context_threshold_tokens:
        rin, rout = price.input_long_context, price.output_long_context
    return (input_tokens * rin + output_tokens * rout) / 1e6


def input_token_upper_bound(messages: list[dict[str, str]], schema: dict[str, Any]) -> int:
    text_bytes = sum(len(m["content"].encode("utf-8")) for m in messages)
    schema_bytes = len(json.dumps(schema).encode("utf-8"))
    return text_bytes + schema_bytes + INPUT_OVERHEAD_TOKENS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class SpendLedger:
    def __init__(self, path: str | Path, max_cost_usd: float, price, run_id: str | None = None):
        if max_cost_usd <= 0:
            raise ValueError("max_cost_usd must be positive")
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_cost_usd = max_cost_usd
        self.price = price
        self.run_id = run_id

    # ------------------------------------------------------------------------------------------ reading
    def records(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:   # a line cut by a crash mid-write: ignore it (its pending line is earlier)
                    continue
        return out

    def summary(self) -> dict[str, Any]:
        return summarize(self.records(), self.max_cost_usd)

    # ------------------------------------------------------------------------------------------ writing
    def _append(self, record: dict[str, Any]) -> None:
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def begin(self, input_upper: int, max_output_tokens: int, meta: dict[str, Any] | None = None) -> str:
        """Check the cap and write a `pending` line. Returns the request's ledger id."""
        worst = request_cost_usd(self.price, input_upper, max_output_tokens)
        spent = self.summary()["spent_usd"]
        rid = uuid.uuid4().hex
        base = {"id": rid, "ts": _now(), "run_id": self.run_id, "worst_case_usd": worst,
                "input_tokens_upper": input_upper, "max_output_tokens": max_output_tokens, **(meta or {})}
        if spent + worst > self.max_cost_usd:
            self._append({"event": "refused", **base, "spent_usd": spent, "max_cost_usd": self.max_cost_usd})
            raise SpendCapReached(
                f"spend cap reached: logged spend ${spent:.4f} + this request's worst case ${worst:.4f} "
                f"> max_cost_usd ${self.max_cost_usd:.2f}; request not sent")
        self._append({"event": "pending", **base})
        return rid

    def complete(self, rid: str, input_tokens: int | None, output_tokens: int | None,
                 meta: dict[str, Any] | None = None) -> float | None:
        cost = (request_cost_usd(self.price, input_tokens, output_tokens)
                if input_tokens is not None and output_tokens is not None else None)
        self._append({"event": "completed", "id": rid, "ts": _now(), "input_tokens": input_tokens,
                      "output_tokens": output_tokens, "cost_usd": cost, **(meta or {})})
        return cost

    def fail(self, rid: str, error: str) -> None:
        self._append({"event": "failed", "id": rid, "ts": _now(), "error": error[:500]})


def summarize(records: list[dict[str, Any]], max_cost_usd: float | None = None) -> dict[str, Any]:
    """Spend from ledger records (see module docstring). A completed request without token counts is counted
    at its worst case."""
    pending = {r["id"]: r for r in records if r.get("event") == "pending"}
    completed = {r["id"]: r for r in records if r.get("event") == "completed"}
    failed = {r["id"] for r in records if r.get("event") == "failed"}
    actual = sum(c["cost_usd"] for i, c in completed.items() if c.get("cost_usd") is not None and i in pending)
    no_tokens = [i for i, c in completed.items() if c.get("cost_usd") is None and i in pending]
    open_ids = [i for i in pending if i not in completed]
    unfinished = sum(pending[i]["worst_case_usd"] for i in open_ids + no_tokens)
    return {
        "requests_sent": len(pending),
        "completed": len(completed),
        "failed": len([i for i in open_ids if i in failed]),
        "interrupted": len([i for i in open_ids if i not in failed]),
        "refused": sum(1 for r in records if r.get("event") == "refused"),
        "input_tokens": sum(c.get("input_tokens") or 0 for c in completed.values()),
        "output_tokens": sum(c.get("output_tokens") or 0 for c in completed.values()),
        "actual_usd": actual,
        "unfinished_worst_case_usd": unfinished,
        "spent_usd": actual + unfinished,
        "max_cost_usd": max_cost_usd,
    }
