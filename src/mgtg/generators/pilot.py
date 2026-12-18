"""M5 pilot: M0, M1 and M2 on a seeded-random sample of HumanEval tasks, open (Ollama) or closed model.

    python -m mgtg.generators.pilot                 # run (resumable: finished cells are skipped) + report
    python -m mgtg.generators.pilot --report-only   # rebuild table/projections from the saved files
    python -m mgtg.generators.pilot --provider closed ...                        # pre-flight + estimate only
    python -m mgtg.generators.pilot --provider closed ... --i-approve-paid-call  # paid run

Task selection (pilot rule): candidates are the census CUTs (results/m2_census.json) with MS(M0) < 1 and
at least N = analysis.min_mutants_N mutants; `--n-tasks` of them are drawn with random.Random(select_seed)
from the candidates in natural order. The selection is saved to <out>/selection.json.

Outputs under <out> (default results/m5_pilot/):
  selection.json, manifest.json, cells/<workspace>__<M0|M1|M2>.json, suites/<workspace>/<label>/*.py,
  attempts.jsonl (one "started"/"finished" line per M1/M2 cell attempt with its run_id, log dir and suite dir),
  summary.json (table rows + projections), table.md.
Raw logs (prompts, outputs, validation, rounds) go to results/runs/<run_id>/<cell>/*.jsonl.

Interruption (Ctrl+C, kill, crash): re-run the same command. Finished cells are skipped. An unfinished cell
starts again under the new run_id; its calls replay from the response cache, and its partial suite dir is
moved to <workspace>/gen/_interrupted/<old run_id>/<label>/. The old logs stay in results/runs/<old run_id>/.
A lock on <out> refuses a second pilot running at the same time.

Closed model (paid, CLAUDE.md rule 4): pre-flight checks that ANTHROPIC_API_KEY is set (environment or `.env`;
never printed), then prints the estimated calls, tokens and dollar cost (upper bound: every call at its output
cap; realistic: the v4 open-model pilot's live-call token counts for the same tasks), and refuses to run without
`--i-approve-paid-call`. During the run every paid request goes through a spend ledger (`<out>/spend.jsonl`,
`mgtg.llm.spend`) with the hard cap `spending.max_cost_usd` for the output dir (all invocations together). If
the next request could exceed the cap, the run stops cleanly: finished cells are kept, the unfinished cell is
resumed by the same command (after raising the cap).
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mgtg.config import load_config
from mgtg.generators.common import GEN_ROOT, GenContext, GenSettings, score_run
from mgtg.generators.m1_baseline import run_m1
from mgtg.generators.m2_mutation_guided import run_m2
from mgtg.llm.base import RunLogger
from mgtg.llm.factory import api_key_present, documented_defaults, make_client
from mgtg.llm.spend import SpendCapReached, SpendLedger, request_cost_usd, summarize
from mgtg.mutation.runner import run_mutmut
from mgtg.subjects.humaneval import workspace_dirname
from mgtg.subjects.workspace import M0_TESTS_DIR
from mgtg.validate.ast_filter import FilterPolicy

METHODS = ("M0", "M1", "M2")
EXIT_SPEND_CAP = 4
EXIT_NOT_APPROVED = 3
EXIT_NO_KEY = 2
DEFAULT_ESTIMATE_FROM = ("results/m5_pilot_v4_s1", "results/m5_pilot_v4_s2", "results/m5_pilot_v4_s3")


# ------------------------------------------------------------------------------------------ selection

def census_candidates(census: dict, min_mutants: int) -> list[str]:
    """Census CUTs with MS(M0) < 1 and >= min_mutants mutants, in natural task order (pilot rule; D34 S65 base)."""
    cuts = sorted(census["cuts"], key=lambda c: int(c["workspace"].rsplit("_", 1)[1]))
    return [c["workspace"] for c in cuts if c.get("mutmut_status") == "ok" and c.get("ms_m0") is not None
            and c["ms_m0"] < 1 and c["n_mutants"] >= min_mutants]


def select_tasks(census: dict, min_mutants: int, n_tasks: int, select_seed: int) -> dict[str, Any]:
    cands = census_candidates(census, min_mutants)
    if len(cands) < n_tasks:
        raise ValueError(f"only {len(cands)} candidates for {n_tasks} tasks")
    chosen = random.Random(select_seed).sample(cands, n_tasks)
    return {"rule": f"census CUTs with ms_m0 < 1 and n_mutants >= {min_mutants}",
            "select_seed": select_seed, "n_candidates": len(cands), "candidates": cands, "chosen": chosen}


def task_id_of(workspace_name: str) -> str:
    return "HumanEval/" + workspace_name.rsplit("_", 1)[1]


# ------------------------------------------------------------------------------------------- running

def _git_commit(base: Path) -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=base, capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):  # pragma: no cover
        return None


def _ollama_version(base_url: str) -> str | None:
    import requests
    try:
        return requests.get(f"{base_url}/api/version", timeout=10).json().get("version")
    except Exception:  # pragma: no cover - recorded as unknown
        return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_run_id(kind: str = "m5_pilot") -> str:
    """Timestamp plus a random part, so two runs started in the same second still differ."""
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{kind}_{uuid.uuid4().hex[:8]}"


def run_m0_cell(ws: Path, cfg) -> tuple[dict[str, Any], Any]:
    start = time.monotonic()
    run = run_mutmut(ws, [M0_TESTS_DIR], cfg.timeouts_s.mutmut_run, cfg.mutation.status_mapping,
                     cfg.mutation.max_children)
    final = score_run(run, dict(cfg.mutation.status_mapping))
    return {"method": "M0", "final": final, "timing": {"wall_clock_s": round(time.monotonic() - start, 3)}}, run


def write_atomic(path: Path, text: str) -> None:
    """An interrupted write must never leave a truncated file that looks finished."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class OutLock:
    """Exclusive lock on an output dir. The OS releases it when the process ends, however it ends."""

    def __init__(self, out: Path):
        self.path = out / ".lock"

    def __enter__(self) -> "OutLock":
        self._fh = open(self.path, "a", encoding="utf-8")
        try:
            fcntl.flock(self._fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._fh.close()
            raise RuntimeError(f"another pilot is running with --out {self.path.parent}") from None
        return self

    def __exit__(self, *exc) -> None:
        self._fh.close()


def cell_label(method: str, seed: int, which: str = "open") -> str:
    return f"{method.lower()}_{which}_s{seed}"


def unfinished_attempts(attempts: Path, cell_key: str) -> list[dict[str, Any]]:
    """Started but not finished attempts of one cell, oldest first."""
    if not attempts.exists():
        return []
    events = [json.loads(line) for line in attempts.read_text(encoding="utf-8").splitlines() if line]
    done = {e["run_id"] for e in events if e["cell_key"] == cell_key and e["event"] == "finished"}
    return [e for e in events if e["cell_key"] == cell_key and e["event"] == "started" and e["run_id"] not in done]


def set_aside_partial(ws: Path, attempt: dict[str, Any]) -> Path | None:
    """Move the partial suite dir of an interrupted attempt to gen/_interrupted/. Never deletes anything."""
    src = ws / attempt["suite_dir"]
    dest = ws / GEN_ROOT / "_interrupted" / attempt["run_id"] / attempt["label"]
    if not src.exists() or dest.exists():
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dest)
    if not any(src.parent.iterdir()):
        src.parent.rmdir()
    return dest


def run_gen_cell(method: str, ws: Path, meta: dict, cfg, base: Path, seed: int, run_dir: Path,
                 B: int | None, reference, use_cache: bool, which: str = "open",
                 ledger: SpendLedger | None = None, log_name: str | None = None) -> dict[str, Any]:
    label = cell_label(method, seed, which)
    logger = RunLogger(run_dir / (log_name or f"{ws.name}__{method}"))
    extra = {"spend_ledger": ledger} if ledger is not None else {}
    client = make_client(cfg, which, logger, base, use_cache=use_cache, **extra)
    ctx = GenContext(workspace=ws, cut_id=meta["task_id"], entry_point=meta["entry_point"], client=client,
                     policy=FilterPolicy.from_config(cfg.validation), settings=GenSettings.from_config(cfg, seed, B),
                     logger=logger, label=label, run_id=run_dir.name, reference_run=reference)
    return (run_m1 if method == "M1" else run_m2)(ctx)


def spend_ledger_for(cfg, out: Path, run_id: str | None = None, max_cost_usd: float | None = None) -> SpendLedger:
    cap = cfg.spending.max_cost_usd if max_cost_usd is None else max_cost_usd
    return SpendLedger(out / "spend.jsonl", cap, cfg.prices_usd_per_mtok.closed, run_id)


def run_tracked_gen_cell(*, cfg, base: Path, out: Path, ws: Path, meta: dict, method: str, seed: int, which: str,
                         run_id: str, run_dir: Path, B: int | None, reference, use_cache: bool,
                         ledger: SpendLedger | None, cell_key: str, suite_dest: Path, log=print) -> dict[str, Any]:
    """One M1/M2 cell with interruption handling, shared by the pilot and the experiment runner (M6).

    Before the run, partial suites of earlier unfinished attempts of `cell_key` (from `<out>/attempts.jsonl`) are
    moved aside; a `started` line is written; logs go to `<run_dir>/<cell_key>/`. On success the suite is copied
    to `suite_dest` and the cell gets `log_dir` and `interrupted_attempts`; the caller writes the cell file and
    then calls `mark_finished`. If the spend cap refuses a request, `aborted_spend_cap` is logged and
    `SpendCapReached` propagates (finished cells stay; the same command resumes this one)."""
    attempts = out / "attempts.jsonl"
    attempt_log = RunLogger(out)
    label = cell_label(method, seed, which)
    previous = unfinished_attempts(attempts, cell_key)
    for old in previous:
        moved = set_aside_partial(ws, old)
        if moved:
            log(f"{cell_key}: partial suite of interrupted run {old['run_id']} moved to {moved}")
    event = {"cell_key": cell_key, "run_id": run_id, "label": label, "suite_dir": f"{GEN_ROOT}/{run_id}/{label}",
             "log_dir": (run_dir / cell_key).relative_to(base).as_posix()}
    attempt_log.log("attempts", {"event": "started", **event, "ts": _now()})
    try:
        cell = run_gen_cell(method, ws, meta, cfg, base, seed, run_dir, B, reference, use_cache, which, ledger,
                            log_name=cell_key)
    except SpendCapReached as exc:
        attempt_log.log("attempts", {"event": "aborted_spend_cap", **event, "ts": _now(), "reason": str(exc)})
        raise
    if suite_dest.exists():
        shutil.rmtree(suite_dest)
    shutil.copytree(ws / cell["suite_dir"], suite_dest)
    cell["log_dir"] = event["log_dir"]
    cell["interrupted_attempts"] = [{"run_id": o["run_id"], "log_dir": o["log_dir"]} for o in previous]
    cell["_attempt_event"] = event
    return cell


def mark_finished(out: Path, cell: dict[str, Any]) -> None:
    """Write the `finished` line of a cell run by `run_tracked_gen_cell` (after its cell file is written)."""
    event = cell.pop("_attempt_event")
    RunLogger(out).log("attempts", {"event": "finished", **event, "ts": _now()})


def run_pilot(cfg, base: Path, out: Path, selection: dict, seed: int, B: int | None, use_cache: bool,
              force: bool = False, log=print, run_id: str | None = None, which: str = "open") -> str:
    """Returns "done", or "spend_cap" if a paid request was refused by the hard cap (finished cells kept)."""
    cells_dir = out / "cells"
    cells_dir.mkdir(parents=True, exist_ok=True)
    run_id = run_id or new_run_id()
    run_dir = base / cfg.paths.results / "runs" / run_id
    ws_root = base / cfg.paths.workspaces / "humaneval"
    ledger = spend_ledger_for(cfg, out, run_id) if which == "closed" else None
    for i, name in enumerate(selection["chosen"], 1):
        ws = ws_root / name
        meta = json.loads((ws / "meta.json").read_text(encoding="utf-8"))
        reference = None
        for method in METHODS:
            path = cells_dir / f"{name}__{method}.json"
            if path.exists() and not force:
                log(f"[{i}/{len(selection['chosen'])}] {name} {method}: exists, skipped")
                continue
            t0 = time.monotonic()
            if method == "M0":
                cell, reference = run_m0_cell(ws, cfg)
                cell.update(cut_id=meta["task_id"], cell="m0")
            else:
                try:
                    cell = run_tracked_gen_cell(
                        cfg=cfg, base=base, out=out, ws=ws, meta=meta, method=method, seed=seed, which=which,
                        run_id=run_id, run_dir=run_dir, B=B, reference=reference, use_cache=use_cache, ledger=ledger,
                        cell_key=f"{name}__{method}", suite_dest=out / "suites" / name / cell_label(method, seed, which),
                        log=log)
                except SpendCapReached as exc:
                    log(f"[{i}/{len(selection['chosen'])}] {name} {method}: STOPPED, {exc}. Finished cells are "
                        f"kept; this cell is not finished and restarts when the same command is run again.")
                    return "spend_cap"
            cell["run_id"] = run_id if method != "M0" else None
            cell["finished_at"] = _now()
            event = cell.pop("_attempt_event", None)
            write_atomic(path, json.dumps(cell, indent=2, default=str))
            if event is not None:
                mark_finished(out, {"_attempt_event": event})
            f = cell["final"]
            log(f"[{i}/{len(selection['chosen'])}] {name} {method}: ms={f.get('ms')} "
                f"calls={cell.get('llm', {}).get('calls', '-')} {time.monotonic() - t0:.0f}s")
    return "done"


# ---------------------------------------------------------------------------------- paid-run estimate

def _live_calls(base: Path, cell: dict) -> list[dict] | None:
    path = base / cell.get("log_dir", "") / "llm_calls.jsonl"
    if not cell.get("log_dir") or not path.exists():
        return None
    calls = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [c for c in calls if not c.get("cached")]


def paid_estimate(cfg, base: Path, tasks: list[str], B: int, sources: list[Path]) -> dict[str, Any]:
    """Estimated calls, tokens and USD for a closed-model pilot over `tasks` (M1 + M2 cells).

    Upper bound: every one of the 2 x B calls per task is sent (no cache replay) and uses the largest output cap;
    input per call = the largest prompt of that task in the source pilots' logs, in UTF-8 bytes (>= tokens), plus
    the largest response schema in bytes and the ledger's overhead allowance (the closed model's prompts may grow
    past the open model's, so this bound is a planning figure; the hard cap is the guarantee). Realistic: the live (not cached) calls of the source pilots for the same
    task and method, mean over the source pilots that have the cell (open-model tokenizer and answer lengths:
    a proxy, not a measurement of the closed model)."""
    from mgtg.llm.dto import GeneratedTest, KillMutantResponse, TestSuiteResponse, wire_schema
    from mgtg.llm.spend import INPUT_OVERHEAD_TOKENS
    schema_bytes = max(len(json.dumps(wire_schema(m)).encode("utf-8"))
                       for m in (TestSuiteResponse, KillMutantResponse, GeneratedTest))
    price = cfg.prices_usd_per_mtok.closed
    max_cap = max(cfg.generation.output_caps.model_dump().values())
    per_task: list[dict[str, Any]] = []
    for ws in tasks:
        max_prompt_bytes = None
        real: dict[str, list[tuple[int, int, int]]] = {"M1": [], "M2": []}
        for src in sources:
            for m in ("M1", "M2"):
                p = src / "cells" / f"{ws}__{m}.json"
                if not p.exists():
                    continue
                cell = json.loads(p.read_text(encoding="utf-8"))
                live = _live_calls(base, cell)
                if live is None:
                    continue
                real[m].append((len(live), sum(c["input_tokens"] or 0 for c in live),
                                sum(c["output_tokens"] or 0 for c in live)))
                for c in live:
                    b = sum(len(x["content"].encode("utf-8")) for x in c["messages"])
                    max_prompt_bytes = b if max_prompt_bytes is None else max(max_prompt_bytes, b)
        row: dict[str, Any] = {"workspace": ws, "upper": None, "realistic": {}}
        calls_up = 2 * B
        if max_prompt_bytes is not None:
            in_up = max_prompt_bytes + schema_bytes + INPUT_OVERHEAD_TOKENS
            row["upper"] = {"calls": calls_up, "input_tokens": calls_up * in_up, "output_tokens": calls_up * max_cap,
                            "usd": calls_up * request_cost_usd(price, in_up, max_cap),
                            "max_prompt_bytes_observed": max_prompt_bytes}
        for m, xs in real.items():
            if xs:
                n = len(xs)
                calls, tin, tout = (sum(x[i] for x in xs) / n for i in range(3))
                row["realistic"][m] = {"calls": calls, "input_tokens": tin, "output_tokens": tout,
                                       "usd": (tin * price.input + tout * price.output) / 1e6, "n_sources": n}
        per_task.append(row)
    known_up = [r["upper"] for r in per_task if r["upper"]]
    known_re = [v for r in per_task for v in r["realistic"].values()]
    tot = lambda xs, k: sum(x[k] for x in xs)   # noqa: E731
    return {
        "tasks": tasks, "B": B, "max_output_cap": max_cap, "sources": [str(s) for s in sources],
        "per_task": per_task,
        "upper": ({k: tot(known_up, k) for k in ("calls", "input_tokens", "output_tokens", "usd")}
                  if len(known_up) == len(per_task) else None),
        "realistic": ({k: tot(known_re, k) for k in ("calls", "input_tokens", "output_tokens", "usd")}
                      if all(len(r["realistic"]) == 2 for r in per_task) else None),
        "max_cost_usd": cfg.spending.max_cost_usd,
        "prices": {"input": price.input, "output": price.output},
    }


def render_estimate(est: dict[str, Any], model: str) -> str:
    def line(label, d):
        if d is None:
            return f"{label}: TBD (no source logs for every task)"
        return (f"{label}: {d['calls']:.0f} calls, {d['input_tokens']:,.0f} input tokens, "
                f"{d['output_tokens']:,.0f} output tokens, ${d['usd']:.4f}")
    lines = [f"Paid-run estimate, {model}, {len(est['tasks'])} tasks x (M1 + M2), B = {est['B']} "
             f"(prices per 1M tokens: input ${est['prices']['input']}, output ${est['prices']['output']}):",
             "  " + line("upper bound (every call sent, at the largest output cap "
                         f"{est['max_output_cap']}; input = largest observed prompt in bytes + allowance)", est["upper"]),
             "  " + line("realistic (live calls of the v4 open-model pilot for these tasks, mean over seeds; "
                         "open-model tokenizer, a proxy)", est["realistic"])]
    for r in est["per_task"]:
        re_ = ", ".join(f"{m} {v['calls']:.1f} calls ${v['usd']:.4f}" for m, v in r["realistic"].items()) or "TBD"
        up = f"${r['upper']['usd']:.4f}" if r["upper"] else "TBD"
        lines.append(f"    {r['workspace']}: upper {up}; realistic {re_}")
    lines.append(f"  hard cap (spending.max_cost_usd, whole output dir): ${est['max_cost_usd']:.2f}")
    if est["upper"] and est["upper"]["usd"] > est["max_cost_usd"]:
        lines.append("  note: the upper bound exceeds the cap; the run stops cleanly if the cap is reached.")
    return "\n".join(lines)


# -------------------------------------------------------------------------------------------- report

def load_cells(out: Path) -> dict[str, dict[str, dict]]:
    cells: dict[str, dict[str, dict]] = {}
    for p in sorted((out / "cells").glob("*.json")):
        ws, method = p.stem.split("__")
        cells.setdefault(ws, {})[method] = json.loads(p.read_text(encoding="utf-8"))
    return cells


def _ms_text(final: dict | None) -> str:
    if not final or final.get("mutmut_status") not in ("ok", "no_mutants"):
        return "n/a" if not final else f"({final.get('mutmut_status')})"
    if final.get("ms") is None:
        return "undefined"
    return f"{final['n_killed']}/{final['n_mutants']} = {final['ms']:.3f}"


def table_rows(cells: dict[str, dict[str, dict]], order: list[str]) -> list[dict[str, Any]]:
    rows = []
    for ws in order:
        c = cells.get(ws, {})
        row: dict[str, Any] = {"workspace": ws, "task_id": task_id_of(ws)}
        for m in METHODS:
            cell = c.get(m)
            row[f"ms_{m}"] = cell["final"].get("ms") if cell else None
            row[f"ms_{m}_text"] = _ms_text(cell["final"] if cell else None)
        for m in ("M1", "M2"):
            cell = c.get(m)
            if cell is None:
                continue
            t = cell["tests"]
            row[f"{m}_calls"] = cell["llm"]["calls"]
            row[f"{m}_accepted"] = t["accepted"]
            row[f"{m}_missed_target"] = t["accepted_missed_target"]
            row[f"{m}_rejected"] = t["rejected"]
            row[f"{m}_first_valid"] = t["first_attempt_valid"]
            row[f"{m}_generated"] = t["generated"]
            row[f"{m}_stop"] = cell["stop_reason"]
            if m == "M2":   # D27; cells from before D27 have neither field
                te = cell.get("targeting_end")
                row["ms_M2_targeting_end_text"] = _ms_text({"mutmut_status": "ok", **te}) if te else "-"
                row["M2_fallback_calls"] = cell.get("fallback_calls", "-")
            row[f"{m}_wall_s"] = cell["timing"]["wall_clock_s"]
            row[f"{m}_time_s"] = cell["timing"]["uncached_equivalent_s"]
        rows.append(row)
    return rows


def _stats(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None}
    return {"n": len(values), "mean": statistics.fmean(values), "median": statistics.median(values),
            "min": min(values), "max": max(values)}


def projections(cells: dict[str, dict[str, dict]], census: dict, cfg) -> dict[str, Any]:
    """Full-experiment estimates from the measured pilot cells. Every input is a saved measurement."""
    n_cuts = census["summary"]["n_cuts"]
    n_seeds = len(cfg.generation.seeds)
    per_method: dict[str, Any] = {}
    for m in ("M1", "M2"):
        cs = [c[m] for c in cells.values() if m in c]
        calls = sum(c["llm"]["calls"] for c in cs)
        lat = sum(c["llm"]["model_latency_s"] for c in cs)
        wall_s = [c["timing"]["wall_clock_s"] for c in cs]
        time_s = [c["timing"]["uncached_equivalent_s"] for c in cs]
        per_method[m] = {
            "n_cells": len(cs),
            "cell_time_s": _stats(time_s),
            "cell_wall_clock_s": _stats(wall_s),
            "cached_latency_s_per_cell": _stats([c["llm"]["cached_latency_s"] for c in cs]),
            "calls_per_cell": _stats([c["llm"]["calls"] for c in cs]),
            "input_tokens_per_cell": _stats([c["llm"]["input_tokens"] for c in cs]),
            "output_tokens_per_cell": _stats([c["llm"]["output_tokens"] for c in cs]),
            "model_latency_per_call_s": (lat / calls) if calls else None,
            "mutmut_s_per_cell": _stats([c["timing"]["mutmut_s"] for c in cs]),
            "validation_s_per_cell": _stats([c["timing"]["validation_s"] for c in cs]),
        }
    cells_per_method = n_cuts * n_seeds
    open_h = {m: (per_method[m]["cell_time_s"]["mean"] or 0) * cells_per_method / 3600 for m in per_method}
    price = cfg.prices_usd_per_mtok.closed
    closed_cost = {}
    for m in per_method:
        pin = per_method[m]["input_tokens_per_cell"]["mean"]
        pout = per_method[m]["output_tokens_per_cell"]["mean"]
        if pin is None or isinstance(price.input, str):
            closed_cost[m] = None
            continue
        closed_cost[m] = cells_per_method * (pin * price.input + pout * price.output) / 1e6
    closed = cfg.models.closed
    providers = {c[m].get("provider") for c in cells.values() for m in ("M1", "M2") if m in c}
    models = sorted({c[m].get("model") for c in cells.values() for m in ("M1", "M2") if m in c} - {None})
    if providers == {closed.provider}:
        token_source = "measured"
        usd_note = (f"measured {', '.join(models)} token counts of these pilot cells (cache replays included, as each "
                    "cell counts them; the actual paid spend is in spend.jsonl); prices from config.yaml")
    elif closed.provider in providers:
        token_source = "mixed"
        usd_note = (f"token counts of cells from several providers ({', '.join(sorted(map(str, providers)))}); "
                    "prices from config.yaml; not a clean estimate")
    else:
        token_source = "proxy"
        usd_note = (f"open-model token counts used as a proxy for {closed.model} (different tokenizer and answer "
                    "lengths); prices from config.yaml; latency TBD (not measured)")
    return {
        "basis": "means over the pilot cells (uncached-equivalent time: measured wall clock plus the originally "
                 "logged latency of every cache hit, so cache hits do not shorten it)",
        "caveat": "pilot tasks come from the subset MS(M0) < 1 and >= N mutants (larger functions, more "
                  "survivors), so per-cell times are likely above the average over all 164 CUTs",
        "humaneval_cuts": n_cuts, "seeds": n_seeds, "cells_per_method_per_model": cells_per_method,
        "per_method": per_method,
        "open_model_hours": {**open_h, "M1+M2": sum(open_h.values())},
        "m0_mutmut_hours_from_census": census["summary"]["mutmut_wall_clock_s_total"] / 3600,
        "closed_model": {
            "calls": {m: (per_method[m]["calls_per_cell"]["mean"] or 0) * cells_per_method for m in per_method},
            "usd": closed_cost,
            "token_source": token_source,
            "usd_note": usd_note,
        },
    }


def _fmt_h(x: float | None) -> str:
    return "TBD" if x is None else f"{x:.1f} h"


def render_table(rows: list[dict[str, Any]], proj: dict[str, Any], selection: dict) -> str:
    head = ("| Task | MS M0 | MS M1 | MS M2 | MS M2 at end of targeting | M1 calls | M2 calls | M2 fallback calls "
            "| M1 acc / rej | M2 acc + missed / rej | M2 stop | M1 time (wall) | M2 time (wall) |")
    lines = [f"Pilot: {len(rows)} tasks, {selection['rule']}, select_seed={selection['select_seed']} "
             f"({selection['n_candidates']} candidates).", "", head, "|" + "---|" * 13]
    for r in rows:
        lines.append(
            f"| {r['task_id']} | {r['ms_M0_text']} | {r['ms_M1_text']} | {r['ms_M2_text']} "
            f"| {r.get('ms_M2_targeting_end_text', '-')} "
            f"| {r.get('M1_calls', '-')} | {r.get('M2_calls', '-')} | {r.get('M2_fallback_calls', '-')} "
            f"| {r.get('M1_accepted', '-')} / {r.get('M1_rejected', '-')} "
            f"| {r.get('M2_accepted', '-')} + {r.get('M2_missed_target', '-')} / {r.get('M2_rejected', '-')} "
            f"| {r.get('M2_stop', '-')} | {_sec(r.get('M1_time_s'))} ({_sec(r.get('M1_wall_s'))}) "
            f"| {_sec(r.get('M2_time_s'))} ({_sec(r.get('M2_wall_s'))}) |")
    pm = proj["per_method"]
    lines += ["", "MS M2 at end of targeting = MS measured when M2 stopped targeting survivors (D27); after that, "
                  "M2 fallback calls are M1-style \"more\" calls that use the rest of B. MS M2 = at end of budget."]
    lines += ["", "time = uncached-equivalent (cache hits counted at their logged latency); (wall) = measured wall "
                  "clock, where cache hits take almost no time."]
    lines += ["", "Measured per cell (mean over pilot cells):", ""]
    for m in pm:
        p = pm[m]
        lines.append(f"- {m}: time {_sec(p['cell_time_s']['mean'])} (wall "
                     f"{_sec(p['cell_wall_clock_s']['mean'])}), calls {_num(p['calls_per_cell']['mean'])}, "
                     f"model latency per call {_sec(p['model_latency_per_call_s'])}, input tokens "
                     f"{_num(p['input_tokens_per_cell']['mean'])}, output tokens {_num(p['output_tokens_per_cell']['mean'])}")
    oh = proj["open_model_hours"]
    lines += ["", f"Projection, open model, {proj['humaneval_cuts']} CUTs x {proj['seeds']} seeds: "
                  f"M1 {_fmt_h(oh.get('M1'))}, M2 {_fmt_h(oh.get('M2'))}, total {_fmt_h(oh.get('M1+M2'))} "
                  f"(sequential). {proj['caveat']}."]
    cc = proj["closed_model"]
    usd = cc["usd"]
    label = "cost" if cc["token_source"] == "measured" else "cost proxy"
    lines.append(f"Projection, closed model: calls M1 {_num(cc['calls'].get('M1'))}, M2 {_num(cc['calls'].get('M2'))}; "
                 f"{label} M1 {_usd(usd.get('M1'))}, M2 {_usd(usd.get('M2'))} ({cc['usd_note']}).")
    return "\n".join(lines) + "\n"


def _sec(x) -> str:
    return "-" if x is None else f"{x:.0f} s"


def _num(x) -> str:
    return "-" if x is None else f"{x:,.0f}"


def _usd(x) -> str:
    return "TBD" if x is None else f"${x:.2f}"


def spend_report(out: Path, max_cost_usd: float | None) -> tuple[dict[str, Any] | None, str]:
    path = out / "spend.jsonl"
    if not path.exists():
        return None, ""
    recs = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    s = summarize(recs, max_cost_usd)
    text = (f"\nSpend (from spend.jsonl): {s['requests_sent']} paid requests sent, {s['completed']} completed "
            f"({s['input_tokens']:,} input / {s['output_tokens']:,} output tokens, ${s['actual_usd']:.4f}); "
            f"{s['interrupted']} interrupted and {s['failed']} failed, counted at their worst case "
            f"${s['unfinished_worst_case_usd']:.4f}; total ${s['spent_usd']:.4f} of the ${max_cost_usd:.2f} cap; "
            f"{s['refused']} request(s) refused by the cap.\n")
    return s, text


def report(cfg, base: Path, out: Path) -> str:
    selection = json.loads((out / "selection.json").read_text(encoding="utf-8"))
    census = json.loads((base / cfg.paths.results / "m2_census.json").read_text(encoding="utf-8"))
    cells = load_cells(out)
    rows = table_rows(cells, selection["chosen"])
    proj = projections(cells, census, cfg)
    text = render_table(rows, proj, selection)
    spend, spend_text = spend_report(out, cfg.spending.max_cost_usd)
    text += spend_text
    (out / "summary.json").write_text(json.dumps({"generated_from": "results files under " + str(out.relative_to(base)),
                                                  "rows": rows, "projections": proj, "spend": spend}, indent=2),
                                      encoding="utf-8")
    (out / "table.md").write_text(text, encoding="utf-8")
    return text


def make_selection(args, cfg, base: Path) -> dict[str, Any]:
    if args.tasks:
        return {"rule": "explicit --tasks", "select_seed": None, "n_candidates": len(args.tasks),
                "candidates": [workspace_dirname(t) for t in args.tasks],
                "chosen": [workspace_dirname(t) for t in args.tasks]}
    census = json.loads((base / cfg.paths.results / "m2_census.json").read_text(encoding="utf-8"))
    return select_tasks(census, cfg.analysis.min_mutants_N, args.n_tasks, args.select_seed)


def _run(args, argv, cfg, base: Path, out: Path, selection: dict) -> str:
    run_id = new_run_id()
    which = args.provider
    mcfg = getattr(cfg.models, which)
    write_atomic(out / "selection.json", json.dumps(selection, indent=2))
    manifest = {
        "run_id": run_id, "started_at": _now(),
        "command": "python -m mgtg.generators.pilot " + " ".join(argv if argv is not None else sys.argv[1:]),
        "git_commit": _git_commit(base),
        "config_sha256": hashlib.sha256(args.config.read_bytes()).hexdigest(),
        "python": platform.python_version(), "platform": platform.platform(),
        "provider": mcfg.provider, "model": mcfg.model,
        "ollama_version": _ollama_version(cfg.models.open.base_url) if which == "open" else None,
        "seed": args.seed, "B": args.B if args.B is not None else cfg.budget.B, "k": cfg.budget.k,
        "r": cfg.budget.r, "tests_per_call": cfg.generation.tests_per_call, "cache": not args.no_cache,
        "temperature": cfg.generation.temperature,
        "documented_sampling_defaults": documented_defaults(mcfg),
        "output_caps": cfg.generation.output_caps.model_dump(),
    }
    if which == "closed":
        manifest.update(thinking=cfg.models.closed.thinking, effort=cfg.models.closed.effort,
                        prices_usd_per_mtok=cfg.prices_usd_per_mtok.closed.model_dump(),
                        max_cost_usd=cfg.spending.max_cost_usd, paid_call_approved_flag=True)
    mpath = out / "manifest.json"   # one entry per invocation, so resumed runs stay traceable
    history = json.loads(mpath.read_text(encoding="utf-8"))["runs"] if mpath.exists() else []
    write_atomic(mpath, json.dumps({"runs": history + [manifest]}, indent=2))
    return run_pilot(cfg, base, out, selection, args.seed, args.B, use_cache=not args.no_cache, force=args.force,
                     log=lambda s: print(s, flush=True), run_id=run_id, which=which)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--out", type=Path, default=None, help="default: <results>/m5_pilot")
    ap.add_argument("--n-tasks", type=int, default=10)
    ap.add_argument("--select-seed", type=int, default=1)
    ap.add_argument("--seed", type=int, default=1, help="generation seed (sent to Ollama; logged only for Anthropic)")
    ap.add_argument("--provider", choices=["open", "closed"], default="open",
                    help="open = Ollama (default); closed = Anthropic, paid (needs --i-approve-paid-call)")
    ap.add_argument("--i-approve-paid-call", action="store_true",
                    help="required for --provider closed; without it only the pre-flight and estimate run")
    ap.add_argument("--estimate-from", type=Path, nargs="*", default=None,
                    help="pilot dirs whose logs give the realistic token estimate (default: the v4 pilot seeds)")
    ap.add_argument("--tasks", nargs="*", help="explicit task ids instead of the seeded selection (dry runs)")
    ap.add_argument("--B", type=int, default=None, help="override the budget (dry runs only)")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--force", action="store_true", help="re-run cells that already exist")
    ap.add_argument("--report-only", action="store_true")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    base = args.config.resolve().parent
    out = (args.out if args.out else base / cfg.paths.results / "m5_pilot").resolve()
    if not args.report_only and args.provider == "closed":
        if not api_key_present(base):
            print("ANTHROPIC_API_KEY is not set (environment or .env): no paid call made.")
            return EXIT_NO_KEY
        selection = make_selection(args, cfg, base)
        sources = [(p if p.is_absolute() else base / p) for p in map(Path, args.estimate_from or DEFAULT_ESTIMATE_FROM)]
        est = paid_estimate(cfg, base, selection["chosen"], args.B if args.B is not None else cfg.budget.B, sources)
        print(render_estimate(est, cfg.models.closed.model), flush=True)
        if not args.i_approve_paid_call:
            print("Refusing to call the paid API without --i-approve-paid-call (nothing was sent).")
            return EXIT_NOT_APPROVED
    out.mkdir(parents=True, exist_ok=True)
    status = "done"
    if not args.report_only:
        with OutLock(out):
            status = _run(args, argv, cfg, base, out, make_selection(args, cfg, base))
    print(report(cfg, base, out))
    return EXIT_SPEND_CAP if status == "spend_cap" else 0


if __name__ == "__main__":
    sys.exit(main())
