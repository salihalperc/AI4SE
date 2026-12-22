"""Post-hoc evaluation: D30 secondary metric (MS as a function of LLM calls, and its area) and the D35 re-evaluation
of every final suite.

    python -m mgtg.experiment.posthoc --run-name open_main        # all M1/M2 cells not yet evaluated
    python -m mgtg.experiment.posthoc --run-name open_main --force
    python -m mgtg.experiment.posthoc --run-name closed_main --exclude-cuts HumanEval_39     # D36

M0 cells have no calls: only their (final) suite is re-evaluated. `--exclude-cuts` leaves CUTs out of the evaluation
and of posthoc.csv. A stopped run resumes with the same command: cells with a posthoc file are skipped.

Never runs during generation and changes no cell file. For every M1/M2 cell of results/experiment/<run_name>/:
1. per-call suites are rebuilt from the saved records (`analysis.pilot_summary.suite_states`): after budget unit
   u (1..calls_used) the suite holds every kept test whose last request (its generating call or its repair) was
   complete by unit u (a format repair shares its call_seq but costs its own unit, `pilot_summary.budget_units`);
2. each distinct suite is evaluated with mutmut in a fresh temp dir (`mutation.runner.run_mutmut`, D14): the
   workspace's solution.py plus that suite's test files (from the workspace's gen dir, else from the output dir's
   suite copy). An empty suite kills nothing (MS 0 on the cell's mutants);
3. MS(u) for u = 1..B; after an early stop (M2 with no survivors) the suite no longer changes, so the last value
   is carried forward to B. AUC = mean of MS(1..B) (the area under the step curve, normalised to [0, 1]).
   `auc_used` = mean over 1..calls_used only.
Check (D35): the re-evaluated final suite must give the cell's stored final MS. `check` is "ok", "MISMATCH" (another
MS) or "NOT_EVALUATED" (mutmut gave no MS: timeout or error). `outcome_changes` lists every mutant whose killed/survived
outcome differs from the stored one, also when the MS is equal. `final_reeval` keeps the re-evaluated statuses (for E,
D8). Each cell's check is printed, and all cells that are not "ok" are listed at the end.
Output: <out>/posthoc/<cell key>.json and <out>/posthoc.csv.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from mgtg.analysis.pilot_summary import suite_states
from mgtg.config import load_config
from mgtg.experiment.metrics import load_calls
from mgtg.experiment.runner import _positive_int, _ws_name, with_max_children
from mgtg.generators.common import score_run
from mgtg.generators.pilot import OutLock, write_atomic
from mgtg.mutation.runner import run_mutmut
from mgtg.subjects.workspace import M0_TESTS_DIR, SOLUTION_FILE

CSV_COLUMNS = ["cell", "cut_id", "method", "provider", "model", "seed", "B", "calls_used", "n_mutants",
               "ms_final_cell", "ms_final_rebuilt", "check", "n_outcome_changes", "auc", "auc_used", "n_distinct_suites"]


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


def final_check(cell: dict, scored: dict[str, Any], mapping: dict[str, str]) -> dict[str, Any]:
    """D35: the re-evaluated final suite against the values stored in the cell file."""
    stored = cell["final"]
    old, new = stored.get("mutant_status") or {}, scored.get("mutant_status") or {}
    evaluated = scored.get("mutmut_status") in ("ok", "no_mutants", "empty")
    changes = [{"mutant": m, "stored": old.get(m), "reevaluated": new.get(m)} for m in sorted(set(old) | set(new))
               if mapping.get(old.get(m)) != mapping.get(new.get(m))] if old and new else []
    check = "NOT_EVALUATED" if not evaluated else "ok" if scored.get("ms") == stored.get("ms") else "MISMATCH"
    return {"ms_final_cell": stored.get("ms"), "ms_final_rebuilt": scored.get("ms"), "check": check,
            "n_outcome_changes": len(changes), "outcome_changes": changes, "final_reeval": scored}


def m0_check(cell: dict, ws: Path, cfg, mutmut=run_mutmut) -> dict[str, Any]:
    """D35 for an M0 cell: the same mutmut run as `pilot.run_m0_cell` (no calls, so no curve)."""
    mapping = dict(cfg.mutation.status_mapping)
    run = mutmut(ws, [M0_TESTS_DIR], cfg.timeouts_s.mutmut_run, mapping, cfg.mutation.max_children)
    return {"n_mutants": cell["final"].get("n_mutants"), "n_distinct_suites": 1,
            **final_check(cell, score_run(run, mapping), mapping)}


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
    final = scored[tuple(sorted(states[-1]["tests"]))]
    defined = all(x is not None for x in ms)
    return {
        "B": B, "calls_used": used, "n_mutants": n_mut, "curve": curve, "ms_by_call": ms,
        "auc": sum(ms) / B if defined else None,
        "auc_used": sum(ms[:used]) / used if defined else None,
        "n_distinct_suites": len([k for k in scored if k]),
        **final_check(cell, final, dict(cfg.mutation.status_mapping)),
    }


def run(cfg, base: Path, out: Path, force: bool = False, log=print, mutmut=run_mutmut,
        exclude: list[str] | None = None) -> list[dict[str, Any]]:
    ws_root = base / cfg.paths.workspaces / "humaneval"
    dest = out / "posthoc"
    dest.mkdir(exist_ok=True)
    rows = []
    paths = [p for p in sorted((out / "cells").glob("*.json")) if p.stem.split("__")[0] not in (exclude or [])]
    for i, p in enumerate(paths, 1):
        cell = json.loads(p.read_text(encoding="utf-8"))
        target = dest / p.name
        if target.exists() and not force:
            res = json.loads(target.read_text(encoding="utf-8"))
        else:
            ws = ws_root / cell["workspace"]
            t0 = time.monotonic()
            if cell["method"] == "M0":
                body = m0_check(cell, ws, cfg, mutmut)
            else:
                calls = load_calls(base / cell["log_dir"] / "llm_calls.jsonl")
                files = suite_test_files(cell, ws, out / "suites" / cell["workspace"] / cell["cell"])
                body = ms_curve(cell, calls, files, ws, cfg, mutmut)
            res = {"cell": p.stem, "cut_id": cell["cut_id"], "method": cell["method"],
                   "provider": cell.get("provider"), "model": cell.get("model"), "seed": cell.get("seed"), **body,
                   "max_children": cfg.mutation.max_children, "wall_clock_s": round(time.monotonic() - t0, 3)}
            write_atomic(target, json.dumps(res, indent=2))
            log(f"[{i}/{len(paths)}] {p.stem}: {res['check']} stored={res['ms_final_cell']} "
                f"reevaluated={res['ms_final_rebuilt']} outcome_changes={res['n_outcome_changes']} "
                f"({res['n_distinct_suites']} suites, {res['wall_clock_s']:.0f}s)")
        rows.append({k: res.get(k) for k in CSV_COLUMNS})
    with open(out / "posthoc.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return rows


def render_checks(rows: list[dict[str, Any]]) -> str:
    """The D35 summary: every cell whose re-evaluated final MS is not the stored one, then equal-MS outcome changes."""
    bad = [r for r in rows if r["check"] != "ok"]
    moved = [r for r in rows if r["check"] == "ok" and r.get("n_outcome_changes")]
    lines = [f"D35 check: {len(rows) - len(bad)} of {len(rows)} cells ok", f"MISMATCH list ({len(bad)}):"]
    lines += [f"  {r['cell']}: {r['check']} stored={r['ms_final_cell']} reevaluated={r['ms_final_rebuilt']}"
              for r in bad] or ["  none"]
    lines.append(f"same MS but different mutant outcomes ({len(moved)}):")
    lines += [f"  {r['cell']}: {r['n_outcome_changes']} mutants" for r in moved] or ["  none"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--force", action="store_true", help="re-evaluate cells that already have a posthoc file")
    ap.add_argument("--exclude-cuts", nargs="+", default=[], metavar="CUT", help="leave these CUTs out (D36)")
    ap.add_argument("--mutmut-max-children", type=_positive_int, default=None, metavar="N",
                    help="mutmut --max-children for this invocation; default: mutation.max_children")
    args = ap.parse_args(argv)
    cfg = with_max_children(load_config(args.config), args.mutmut_max_children)
    base = args.config.resolve().parent
    out = base / cfg.paths.results / "experiment" / args.run_name
    if not (out / "cells").is_dir():
        print(f"no cells in {out}")
        return 1
    exclude = [_ws_name(c) for c in args.exclude_cuts]
    unknown = [c for c in exclude if not list((out / "cells").glob(f"{c}__*.json"))]
    if unknown:
        print(f"no cells of {unknown} in {out}")
        return 1
    with OutLock(out):
        rows = run(cfg, base, out, args.force, log=lambda s: print(s, flush=True), exclude=exclude)
    print(f"wrote {out / 'posthoc.csv'} ({len(rows)} cells; excluded CUTs: {exclude or 'none'})")
    print(render_checks(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
