"""Replay demo (D38): run ONE experiment cell again, step by step, from the response cache only.

    python -m mgtg.demo                                   # open model, a cell with a kill in the targeting phase
    python -m mgtg.demo --model closed                    # the same for the closed model, no spend
    python -m mgtg.demo --cut HumanEval_43 --method M2 --model open --seed 3 --pause

What is replayed and what is live: the model's answers come from `results/cache/`. Everything else runs again on this
machine with the code of the experiment (`run_m1` / `run_m2`): AST filter, sandboxed pytest, mutmut, coverage.

No model can be called. The client is built without the project's `.env`, its transport is removed, and a request that
is not in the cache raises `CacheMiss`, which ends the demo with exit code 3. The cache is opened read-only.

Nothing below `results/` or `workspaces/` is written: the workspace is copied to a fresh temp directory, which also
gets the suite, the logs and the cell summary. The recorded cell file is only read, to compare the final numbers.

"MS now" is measured before each next request and at the end, on the tests kept so far. If tests of one answer are
repaired, this differs from the post-hoc curve (D30), which assigns each test to its own last request.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from mgtg.config import load_config
from mgtg.experiment import coverage_tool
from mgtg.experiment.runner import _ws_name, cell_key
from mgtg.generators.common import GenContext, GenSettings, score_run, solution_code
from mgtg.generators.m1_baseline import run_m1
from mgtg.generators.m2_mutation_guided import run_m2
from mgtg.generators.pilot import cell_label
from mgtg.llm.base import Completion, LLMClient, LLMError, ResponseCache, RunLogger
from mgtg.llm.factory import make_client
from mgtg.subjects.workspace import M0_TESTS_DIR, SOLUTION_FILE
from mgtg.validate.ast_filter import FilterPolicy

EXIT_USAGE = 2
EXIT_CACHE_MISS = 3
# Cells whose recorded run kills a targeted mutant in the targeting phase: model -> (CUT, seed).
DEFAULT_CELLS = {"open": ("HumanEval_126", 2), "closed": ("HumanEval_134", 1)}
WIDTH = 100


class CacheMiss(LLMError):
    """A request of the replayed cell is not in the response cache."""


class ReadOnlyCache(ResponseCache):
    """The experiment's cache, never written (the parent would create the directory)."""

    def __init__(self, cache_dir: str | Path):
        self.dir = Path(cache_dir)

    def put(self, key: str, completion: Completion) -> None:
        raise RuntimeError("the demo never writes to the response cache")


class _NoSession:
    """Stands in for the HTTP session of the Ollama client."""

    def post(self, *args: Any, **kwargs: Any):
        raise requests.ConnectionError("the demo is offline")


def cache_only_client(cfg, which: str, cache_root: Path, out: Path, logger: RunLogger) -> LLMClient:
    """The experiment's client (same cache keys) with a read-only cache and without any way to send a request."""
    client = make_client(cfg, which, logger, base_dir=out, use_cache=False)   # `out` has no .env: no key is loaded
    client.cache = ReadOnlyCache(cache_root / which)
    if hasattr(client, "session"):
        client.session = _NoSession()

    def refuse(messages, schema, seed):
        raise CacheMiss(f"request with seed {seed} is not in {client.cache.dir}")

    client._complete = refuse
    return client


def printable(text: str) -> str:
    """Generated text without control characters (it could contain terminal escape sequences)."""
    return "".join(c if c.isprintable() or c in "\n\t" else "?" for c in text)


class Console:
    def __init__(self, pause: bool = False, out=print, ask=input):
        self.pause, self.out, self.ask = pause, out, ask

    def title(self, text: str) -> None:
        self.out("\n" + f"== {text} ".ljust(WIDTH, "="))

    def line(self, text: str = "") -> None:
        self.out(printable(text))

    def block(self, text: str) -> None:
        for ln in text.strip("\n").splitlines():
            self.line("    | " + ln)

    def step(self) -> None:
        if self.pause:
            try:
                self.ask("  [Enter] ")
            except EOFError:      # no terminal: go on without pausing
                self.pause = False


@dataclass
class DemoContext(GenContext):
    """GenContext that prints each step. It changes no decision: every method calls the original one. The one shortcut
    is that mutmut is not repeated for a suite that was already measured."""
    ui: Console = field(default_factory=Console)
    _measured: dict[tuple, Any] = field(default_factory=dict)
    _last_run: Any = None

    def mutmut(self, test_paths=None):
        key = (tuple(sorted(self.accepted.items())), tuple(test_paths or ()))
        if key not in self._measured:
            self._measured[key] = super().mutmut(test_paths)
        self._last_run = self._measured[key]
        return self._last_run

    def show_ms(self) -> None:
        sc = score_run(self.mutmut(), self.settings.status_mapping)
        ms = "n/a (mutmut: " + sc["mutmut_status"] + ")" if sc["ms"] is None else \
            f"{sc['ms']:.3f} ({sc['n_killed']} of {sc['n_mutants']} mutants killed)"
        self.ui.line(f"  >> MS now: {ms}, {len(self.accepted)} tests, after call {self.budget.used}")

    def call(self, messages, response_model, purpose, prompt, context=None):
        if self.budget.used:
            self.show_ms()
            self.ui.step()
        target = (context or {}).get("target_mutant")
        self.ui.title(f"call {self.budget.used + 1} of {self.settings.B}: {purpose} (phase: {self.phase})")
        if purpose == "kill_mutant":
            self.ui.line(f"  Surviving mutant chosen as target: {target}")
            self.ui.block(self._last_run.by_name()[target].diff)
        try:
            res = super().call(messages, response_model, purpose, prompt, context)
        except CacheMiss as exc:
            raise CacheMiss(f"call {self.budget.used + 1} ({purpose}): {exc}") from exc
        u = res.usage
        self.ui.line(f"  Answer: {'CACHED' if u.n_cached == u.n_calls else 'NOT CACHED'}, prompt {prompt.name}, "
                     f"{u.input_tokens} input / {u.output_tokens} output tokens"
                     + (f", {u.n_calls} calls (format repair)" if u.n_calls > 1 else ""))
        if res.parsed is None:
            self.ui.line(f"  No usable answer: {res.error}")
        elif getattr(res.parsed, "analysis", None):
            self.ui.line(f"  Model's reasoning: {res.parsed.analysis}")
        return res

    def validate(self, test, attempt, target):
        self.ui.line()
        self.ui.line(f"  Test {test.test_name}" + (f" (repair {attempt})" if attempt else ""))
        self.ui.block(test.test_code)
        att, name, code = super().validate(test, attempt, target)
        static_ok = att.status != "rejected_static"
        self.ui.line("    AST filter:          " + ("ok" if static_ok else f"REJECTED: {att.reason}"))
        if static_ok:
            self.ui.line("    Passes on original:  " + ("yes" if att.passes_original else f"NO: {att.reason}"))
        if att.kills_target is not None:
            self.ui.line("    Target mutant:       " + ("KILLED" if att.kills_target else "MISSED (it survives this test)"))
        if att.renamed_from:
            self.ui.line(f"    Renamed to {name} (the name was already used)")
        self.ui.step()
        return att, name, code

    def process_test(self, *args, **kwargs):
        rec = super().process_test(*args, **kwargs)
        self.ui.line("    => " + {"accepted": "added to the suite", "accepted_missed_target": "kept, target missed (D3)",
                                  "rejected": "dropped"}[rec.status])
        return rec


def compare_with_record(ui: Console, base: Path, cfg, which: str, key: str, cell: dict[str, Any]) -> None:
    path = base / cfg.paths.results / "experiment" / f"{which}_main" / "cells" / f"{key}.json"
    if not path.exists():
        ui.line("  Recorded run:   none (this cell is not part of the main experiment)")
        return
    old = json.loads(path.read_text(encoding="utf-8"))
    pairs = {"MS": (old["final"].get("ms"), cell["final"].get("ms")),
             "calls": (old["budget"]["calls_used"], cell["budget"]["calls_used"]),
             "mutant outcomes": (old["final"].get("mutant_status"), cell["final"].get("mutant_status"))}
    differs = [k for k, (a, b) in pairs.items() if a != b]
    ui.line(f"  Recorded run:   {'DIFFERS in ' + ', '.join(differs) if differs else 'same MS, calls and mutant outcomes'}")


def run_demo(cfg, base: Path, ws_name: str, method: str, which: str, seed: int, ui: Console) -> dict[str, Any]:
    """Replay one cell. Returns the cell summary plus `coverage` and `out`. Raises CacheMiss or FileNotFoundError."""
    source = base / cfg.paths.workspaces / "humaneval" / ws_name
    if not (source / SOLUTION_FILE).exists():
        raise FileNotFoundError(f"no workspace {source}; build it with `python -m mgtg.subjects.humaneval`")
    out = Path(tempfile.mkdtemp(prefix="mgtg_demo_"))
    ws = out / "workspace" / ws_name
    ws.mkdir(parents=True)
    for name in (SOLUTION_FILE, "meta.json"):
        shutil.copy2(source / name, ws / name)
    shutil.copytree(source / M0_TESTS_DIR, ws / M0_TESTS_DIR, ignore=shutil.ignore_patterns("__pycache__"))
    meta = json.loads((ws / "meta.json").read_text(encoding="utf-8"))
    logger = RunLogger(out / "logs")
    client = cache_only_client(cfg, which, base / cfg.paths.cache, out, logger)
    ctx = DemoContext(workspace=ws, cut_id=meta["task_id"], entry_point=meta["entry_point"], client=client,
                      policy=FilterPolicy.from_config(cfg.validation), settings=GenSettings.from_config(cfg, seed),
                      logger=logger, label=cell_label(method, seed, which), run_id="demo", ui=ui)

    key = cell_key(ws_name, method, which, seed)
    ui.title(f"replay of {key}")
    ui.line(f"  Function {meta['task_id']}, method {method}, model {client.model}, seed {seed}, budget B = {ctx.settings.B}")
    ui.line("  Model answers: response cache only. Filter, tests and mutmut: run now.")
    ui.line(f"  Output: {out}")
    ui.title("function under test")
    ui.block(solution_code(ws))
    ui.step()

    cell = (run_m1 if method == "M1" else run_m2)(ctx)
    ctx.show_ms()
    ui.step()
    cov = coverage_tool.measure(ws, ctx.suite_files(), ctx.settings.test_timeout_s, ctx.settings.max_file_bytes)
    cell["coverage"], cell["out"] = cov, str(out)
    (out / "cell.json").write_text(json.dumps(cell, indent=2, default=str), encoding="utf-8")

    final, pct = cell["final"], lambda x: "n/a" if x is None else f"{x:.1%}"
    ui.title("result")
    ui.line("  Mutation score: " + ("n/a" if final["ms"] is None else
                                    f"{final['ms']:.3f} ({final['n_killed']} of {final['n_mutants']} mutants killed)"))
    ui.line(f"  Coverage:       line {pct(cov['line_coverage'])}, branch {pct(cov['branch_coverage'])}")
    ui.line(f"  Calls used:     {cell['budget']['calls_used']} of {cell['budget']['B']}, "
            f"{cell['llm']['cached_calls']} from the cache; stopped because: {cell['stop_reason']}")
    ui.line(f"  Tests:          {cell['tests']['kept']} kept of {cell['tests']['generated']} generated")
    if method == "M2":
        ui.line(f"  Targets:        {sum(bool(r['final_kills_target']) for r in cell['test_records'])} killed of "
                f"{len(cell['targeted'])} targeted")
    compare_with_record(ui, base, cfg, which, key, cell)
    return cell


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Replay one experiment cell from the response cache (offline, no spend).")
    ap.add_argument("--cut", help="e.g. HumanEval_43 (default: a cell with a kill in the targeting phase)")
    ap.add_argument("--method", choices=("M1", "M2"), default="M2")
    ap.add_argument("--model", choices=("open", "closed"), default="open")
    ap.add_argument("--seed", type=int, help="run seed (default: the default cell's seed, or 1 with --cut)")
    ap.add_argument("--pause", action="store_true", help="wait for Enter between steps")
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    args = ap.parse_args(argv)
    default_cut, default_seed = DEFAULT_CELLS[args.model]
    cut = _ws_name(args.cut) if args.cut else default_cut
    seed = args.seed if args.seed is not None else (1 if args.cut else default_seed)
    ui = Console(args.pause)
    ui.line(f"Chosen cell: {cell_key(cut, args.method, args.model, seed)}"
            + ("" if args.cut else " (default)"))
    try:
        run_demo(load_config(args.config), args.config.resolve().parent, cut, args.method, args.model, seed, ui)
    except CacheMiss as exc:
        sys.stdout.flush()
        print(f"\nABORTED: {printable(str(exc))}.\nThis cell cannot be replayed from the cache. No model was called.",
              file=sys.stderr)
        return EXIT_CACHE_MISS
    except FileNotFoundError as exc:
        print(f"\nABORTED: {exc}", file=sys.stderr)
        return EXIT_USAGE
    return 0


if __name__ == "__main__":
    sys.exit(main())
