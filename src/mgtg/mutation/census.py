"""Mutant census: mutmut with the M0 tests on every HumanEval workspace (no LLM).

Used to size the experiment and to choose N for the subset "CUTs with >= N mutants" (D5).
MS here is MS(M0) without equivalence filtering (E is computed only at analysis time, D8).

Usage: python -m mgtg.mutation.census [--config config.yaml] [--thresholds 3 5 10 15 20]
Writes results/m2_census.json.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from mgtg.config import load_config
from mgtg.mutation.runner import run_mutmut
from mgtg.mutation.score import map_statuses, mutation_score
from mgtg.subjects.workspace import M0_TESTS_DIR


def _natural_key(p: Path) -> int:
    return int(p.name.rsplit("_", 1)[1])


def summarize(entries: list[dict], thresholds: list[int]) -> dict:
    """Aggregate per-CUT census entries. Pure function (unit-tested)."""
    ok = [e for e in entries if e["mutmut_status"] in ("ok", "no_mutants")]
    counts = [e["n_mutants"] for e in ok]
    below = [e for e in ok if e["ms_m0"] is not None and e["ms_m0"] < 1]
    status_totals: dict[str, int] = {}
    for e in ok:
        for k, v in e["status_counts"].items():
            status_totals[k] = status_totals.get(k, 0) + v
    return {
        "n_cuts": len(entries),
        "n_mutmut_ok": len(ok),
        "n_mutmut_failed": len(entries) - len(ok),
        "failed_cuts": [e["workspace"] for e in entries if e["mutmut_status"] not in ("ok", "no_mutants")],
        "mutants_per_cut": {
            "min": min(counts) if counts else None,
            "median": statistics.median(counts) if counts else None,
            "mean": statistics.fmean(counts) if counts else None,
            "max": max(counts) if counts else None,
            "total": sum(counts),
        },
        "n_cuts_zero_mutants": sum(c == 0 for c in counts),
        "cuts_zero_mutants": [e["workspace"] for e in ok if e["n_mutants"] == 0],
        "n_cuts_ms_m0_below_1": len(below),
        "cuts_ms_m0_below_1": [e["workspace"] for e in below],
        "status_totals": status_totals,
        "by_threshold": {
            str(n): {
                "n_cuts_with_at_least_n_mutants": sum(c >= n for c in counts),
                "n_of_those_with_ms_m0_below_1": sum(1 for e in below if e["n_mutants"] >= n),
            }
            for n in thresholds
        },
        "mutmut_wall_clock_s_total": round(sum(e["wall_clock_s"] for e in entries), 3),
    }


def census_workspace(ws: Path, cfg) -> dict:
    run = run_mutmut(ws, [M0_TESTS_DIR], cfg.timeouts_s.mutmut_run, cfg.mutation.status_mapping,
                     cfg.mutation.max_children)
    entry = {"workspace": ws.name, "mutmut_status": run.status, "wall_clock_s": round(run.wall_clock_s, 3)}
    if run.note:
        entry["note"] = run.note
    if run.status == "no_mutants":
        entry.update({"n_mutants": 0, "n_killed": 0, "ms_m0": None, "status_counts": {}, "survivors": []})
        return entry
    if run.status != "ok":
        entry["output_tail"] = run.output_tail
        return entry
    score = mutation_score(map_statuses({m.name: m.status for m in run.mutants}, cfg.mutation.status_mapping))
    entry.update({
        "n_mutants": score.total,
        "n_killed": score.killed,
        "ms_m0": score.value,
        "status_counts": run.status_counts(),
        "survivors": [m.name for m in run.survivors()],
    })
    return entry


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--thresholds", type=int, nargs="+", default=[3, 5, 10, 15, 20])
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    base = args.config.resolve().parent
    he_root = base / cfg.paths.workspaces / "humaneval"
    workspaces = sorted((p for p in he_root.iterdir() if p.is_dir()), key=_natural_key)[: args.limit]

    t0 = time.monotonic()
    entries = []
    for i, ws in enumerate(workspaces, 1):
        entries.append(census_workspace(ws, cfg))
        if i % 20 == 0:
            print(f"  {i}/{len(workspaces)} done ({time.monotonic() - t0:.0f}s)", flush=True)
    total_s = time.monotonic() - t0

    summary = summarize(entries, sorted(args.thresholds))
    summary["census_wall_clock_s_total"] = round(total_s, 3)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "command": " ".join([Path(sys.executable).name, "-m", "mgtg.mutation.census", *(argv if argv is not None else sys.argv[1:])]),
        "versions": {"python": platform.python_version(), "platform": platform.platform()},
        "cpu_count": os.cpu_count(),
        "max_children": cfg.mutation.max_children,
        "summary": summary,
        "cuts": entries,
    }
    out = base / cfg.paths.results / "m2_census.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=1))
    print(f"report: {os.path.relpath(out)}")
    return 0 if summary["n_mutmut_failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
