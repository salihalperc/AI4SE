"""D30 secondary metric, computed after the runs: MS as a function of LLM calls, and its area.

    python -m mgtg.experiment.posthoc --run-name open_main        # all M1/M2 cells not yet evaluated
    python -m mgtg.experiment.posthoc --run-name open_main --force

Never runs during generation and changes no cell file. For every M1/M2 cell of results/experiment/<run_name>/:
1. per-call suites are rebuilt from the saved records (`analysis.pilot_summary.suite_states`): after budget unit
   u (1..calls_used) the suite holds every kept test whose last request (its generating call or its repair) has
   call_seq <= u;
2. each distinct suite is evaluated with mutmut in a fresh temp dir (`mutation.runner.run_mutmut`, D14): the
   workspace's solution.py plus that suite's test files (from the workspace's gen dir, else from the output dir's
   suite copy). An empty suite kills nothing (MS 0 on the cell's mutants);
3. MS(u) for u = 1..B; after an early stop (M2 with no survivors) the suite no longer changes, so the last value
   is carried forward to B. AUC = mean of MS(1..B) (the area under the step curve, normalised to [0, 1]).
   `auc_used` = mean over 1..calls_used only.
Check: the rebuilt final suite must give the cell's final MS (same tests, same mutmut); a mismatch is recorded.
Output: <out>/posthoc/<cell key>.json and <out>/posthoc.csv.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from mgtg.analysis.pilot_summary import suite_states
from mgtg.config import load_config
from mgtg.experiment.metrics import load_calls
from mgtg.generators.common import score_run
from mgtg.mutation.runner import run_mutmut
from mgtg.subjects.workspace import SOLUTION_FILE

CSV_COLUMNS = ["cell", "cut_id", "method", "provider", "model", "seed", "B", "calls_used", "n_mutants",
               "ms_final_cell", "ms_final_rebuilt", "check", "auc", "auc_used", "n_distinct_suites"]


def suite_test_files(cell: dict, ws: Path, suite_copy: Path) -> dict[str, Path]:
    """final test name -> file on disk (workspace gen dir first, then the output dir's suite copy)."""
    out = {}
    for r in cell["test_records"]:
        name = r.get("final_name")
        if not name:
            continue
        p = ws / r["file"] if r.get("file") else None
        if p is None or not p.is_file():
            p = suite_copy / f"{name}.py"
        if not p.is_file():
            raise FileNotFoundError(f"test file of {name} not found in {ws} or {suite_copy}")
        out[name] = p
    return out


def evaluate_suite(ws: Path, files: list[Path], cfg, mutmut=run_mutmut) -> dict[str, Any]:
    """mutmut on solution.py + the given test files, in a fresh temp workspace."""
    with tempfile.TemporaryDirectory(prefix="mgtg_posthoc_") as tmp:
        stage = Path(tmp) / "ws"
        (stage / "tests_posthoc").mkdir(parents=True)
        shutil.copy2(ws / SOLUTION_FILE, stage / SOLUTION_FILE)
        rels = []
        for f in files:
            shutil.copy2(f, stage / "tests_posthoc" / f.name)
            rels.append(f"tests_posthoc/{f.name}")
        run = mutmut(stage, rels, cfg.timeouts_s.mutmut_run, dict(cfg.mutation.status_mapping), cfg.mutation.max_children)
    return score_run(run, dict(cfg.mutation.status_mapping))


def ms_curve(cell: dict, calls: list[dict], files: dict[str, Path], ws: Path, cfg, mutmut=run_mutmut) -> dict[str, Any]:
    B, used = cell["budget"]["B"], cell["budget"]["calls_used"]
    n_mut = cell["final"].get("n_mutants")
    states = suite_states(cell, calls)
    scored: dict[tuple, dict] = {}
    curve = []
    for s in states:
        key = tuple(sorted(s["tests"]))
        if key not in scored:
            scored[key] = ({"ms": 0.0 if n_mut else None, "n_killed": 0, "n_mutants": n_mut, "mutmut_status": "empty"}
                           if not key else evaluate_suite(ws, [files[n] for n in key], cfg, mutmut))
        sc = scored[key]
        curve.append({"after_call": s["after_call"], "phase": s["phase"], "n_tests": s["n_tests"], "ms": sc.get("ms"),
                      "n_killed": sc.get("n_killed"), "mutmut_status": sc.get("mutmut_status")})
    if not curve:
        raise ValueError("cell used no calls")
    ms = [c["ms"] for c in curve] + [curve[-1]["ms"]] * (B - used)
    final_rebuilt = curve[-1]
    defined = all(x is not None for x in ms)
    return {
        "B": B, "calls_used": used, "n_mutants": n_mut, "curve": curve, "ms_by_call": ms,
        "auc": sum(ms) / B if defined else None,
        "auc_used": sum(ms[:used]) / used if defined else None,
        "n_distinct_suites": len([k for k in scored if k]),
        "ms_final_cell": cell["final"].get("ms"), "ms_final_rebuilt": final_rebuilt["ms"],
        "check": "ok" if final_rebuilt["ms"] == cell["final"].get("ms") else "MISMATCH",
    }


def run(cfg, base: Path, out: Path, force: bool = False, log=print, mutmut=run_mutmut) -> list[dict[str, Any]]:
    ws_root = base / cfg.paths.workspaces / "humaneval"
    dest = out / "posthoc"
    dest.mkdir(exist_ok=True)
    rows = []
    for p in sorted((out / "cells").glob("*.json")):
        cell = json.loads(p.read_text(encoding="utf-8"))
        if cell.get("method") not in ("M1", "M2"):
            continue
        target = dest / p.name
        if target.exists() and not force:
            res = json.loads(target.read_text(encoding="utf-8"))
        else:
            ws = ws_root / cell["workspace"]
            calls = load_calls(base / cell["log_dir"] / "llm_calls.jsonl")
            files = suite_test_files(cell, ws, out / "suites" / cell["workspace"] / cell["cell"])
            res = {"cell": p.stem, "cut_id": cell["cut_id"], "method": cell["method"],
                   "provider": cell.get("provider"), "model": cell.get("model"), "seed": cell.get("seed"),
                   **ms_curve(cell, calls, files, ws, cfg, mutmut)}
            target.write_text(json.dumps(res, indent=2), encoding="utf-8")
            log(f"{p.stem}: auc={res['auc']} final={res['ms_final_rebuilt']} ({res['check']}, "
                f"{res['n_distinct_suites']} suites)")
        rows.append({k: res.get(k) for k in CSV_COLUMNS})
    with open(out / "posthoc.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--force", action="store_true", help="re-evaluate cells that already have a posthoc file")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    base = args.config.resolve().parent
    out = base / cfg.paths.results / "experiment" / args.run_name
    if not (out / "cells").is_dir():
        print(f"no cells in {out}")
        return 1
    rows = run(cfg, base, out, args.force, log=lambda s: print(s, flush=True))
    bad = [r["cell"] for r in rows if r["check"] != "ok"]
    print(f"wrote {out / 'posthoc.csv'} ({len(rows)} cells; final-MS check mismatches: {len(bad)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
