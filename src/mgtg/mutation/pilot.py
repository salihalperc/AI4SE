"""Milestone M2 pilot: mutmut on N HumanEval workspaces with their M0 tests.

For each workspace it records:
- per-mutant status, mapped outcome, diff, and the MS of M0 (no equivalence filtering; E is computed only
  at analysis time, D8);
- wall-clock time of the mutmut run (for the runtime estimate);
- a repeat run in a new temp dir, to check that mutant ids and diffs are stable across evaluations (needed
  to compare suites and compute E);
- a cross-check of the single-mutant mechanism: the M0 tests are run through `run_tests_on_mutant` on
  the original, on every surviving mutant and on up to `--cross-check-killed` killed mutants. The result
  must agree with mutmut (original passes, survivors pass, killed fail).

Writes results/m2_pilot.json and results/mutation_tool.json.

Usage: python -m mgtg.mutation.pilot [--config config.yaml] [--n 5] [--cross-check-killed 3]
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from mgtg.config import load_config
from mgtg.mutation.runner import run_mutmut, run_tests_on_mutant
from mgtg.mutation.score import map_statuses, mutation_score
from mgtg.mutation.tool_info import tool_info
from mgtg.subjects.humaneval import workspace_dirname
from mgtg.subjects.workspace import M0_TESTS_DIR


def _natural_key(task_dir: Path) -> int:
    return int(task_dir.name.rsplit("_", 1)[1])


def pilot_workspace(ws: Path, cfg, cross_check_killed: int) -> dict:
    timeout = cfg.timeouts_s.mutmut_run
    mapping = cfg.mutation.status_mapping
    run = run_mutmut(ws, [M0_TESTS_DIR], timeout, mapping, cfg.mutation.max_children)
    entry: dict = {"workspace": ws.name, "mutmut_status": run.status, "wall_clock_s": round(run.wall_clock_s, 3)}
    if run.status != "ok":
        entry["output_tail"] = run.output_tail
        return entry

    score = mutation_score(map_statuses({m.name: m.status for m in run.mutants}, mapping))
    entry.update({
        "n_mutants": score.total,
        "n_killed": score.killed,
        "ms_m0_without_equivalence_filter": score.value,
        "status_counts": run.status_counts(),
        "mutants": [
            {"name": m.name, "status": m.status, "outcome": m.outcome, "exit_code": m.exit_code,
             "duration_s": m.duration_s, "diff": m.diff}
            for m in run.mutants
        ],
    })

    repeat = run_mutmut(ws, [M0_TESTS_DIR], timeout, mapping, cfg.mutation.max_children)
    entry["repeat_run"] = {
        "mutmut_status": repeat.status,
        "wall_clock_s": round(repeat.wall_clock_s, 3),
        "same_ids_and_diffs": [(m.name, m.diff) for m in repeat.mutants] == [(m.name, m.diff) for m in run.mutants],
        "same_statuses": [(m.name, m.status) for m in repeat.mutants] == [(m.name, m.status) for m in run.mutants],
    }

    assert run.mutated_source is not None
    killed = [m for m in run.mutants if m.outcome == "killed"][:cross_check_killed]
    targets = [("", "original", "passed")] + [(m.name, m.status, "passed") for m in run.survivors()] + [
        (m.name, m.status, "failed") for m in killed
    ]
    checks = []
    t0 = time.monotonic()
    for name, status, expected in targets:
        res = run_tests_on_mutant(ws, [M0_TESTS_DIR], run.mutated_source, name, cfg.timeouts_s.test_run)
        checks.append({"mutant": name or "<original>", "mutmut_status": status, "expected": expected,
                       "observed": res.status, "agrees": res.status == expected})
    entry["single_mutant_cross_check"] = {
        "n_checked": len(checks),
        "n_agree": sum(c["agrees"] for c in checks),
        "wall_clock_s": round(time.monotonic() - t0, 3),
        "checks": checks,
    }
    return entry


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--n", type=int, default=5, help="first N HumanEval workspaces (by task number)")
    ap.add_argument("--cross-check-killed", type=int, default=3)
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    base = args.config.resolve().parent
    results_dir = base / cfg.paths.results
    results_dir.mkdir(parents=True, exist_ok=True)

    info = tool_info()
    info["status_mapping_used"] = dict(cfg.mutation.status_mapping)
    (results_dir / "mutation_tool.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")

    he_root = base / cfg.paths.workspaces / "humaneval"
    workspaces = sorted((p for p in he_root.iterdir() if p.is_dir()), key=_natural_key)[: args.n]
    if len(workspaces) < args.n:
        print(f"only {len(workspaces)} workspaces found under {he_root}; run `python -m mgtg.subjects.humaneval` first")
        return 2

    entries = []
    for ws in workspaces:
        e = pilot_workspace(ws, cfg, args.cross_check_killed)
        entries.append(e)
        if e["mutmut_status"] == "ok":
            cc = e["single_mutant_cross_check"]
            print(f"{ws.name}: {e['n_mutants']} mutants, {e['n_killed']} killed, "
                  f"MS(M0)={e['ms_m0_without_equivalence_filter']:.3f}, mutmut {e['wall_clock_s']:.2f}s, "
                  f"repeat stable={e['repeat_run']['same_ids_and_diffs']}, "
                  f"single-mutant agree {cc['n_agree']}/{cc['n_checked']} ({cc['wall_clock_s']:.2f}s)")
        else:
            print(f"{ws.name}: mutmut {e['mutmut_status']}")

    ok = [e for e in entries if e["mutmut_status"] == "ok"]
    times = [e["wall_clock_s"] for e in ok]
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "command": " ".join([Path(sys.executable).name, "-m", "mgtg.mutation.pilot", *(argv if argv is not None else sys.argv[1:])]),
        "versions": {"python": platform.python_version(), "mutmut": info["version"], "platform": platform.platform()},
        "cpu_count": os.cpu_count(),
        "max_children": cfg.mutation.max_children,
        "summary": {
            "n_workspaces": len(entries),
            "n_mutmut_ok": len(ok),
            "mutmut_wall_clock_s_per_workspace": {
                "min": min(times) if times else None,
                "max": max(times) if times else None,
                "mean": (sum(times) / len(times)) if times else None,
            },
            "all_repeat_runs_stable": all(e["repeat_run"]["same_ids_and_diffs"] for e in ok),
            "all_single_mutant_checks_agree": all(
                e["single_mutant_cross_check"]["n_agree"] == e["single_mutant_cross_check"]["n_checked"] for e in ok
            ),
        },
        "workspaces": entries,
    }
    (results_dir / "m2_pilot.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"reports: {os.path.relpath(results_dir / 'm2_pilot.json')}, {os.path.relpath(results_dir / 'mutation_tool.json')}")
    return 0 if len(ok) == len(entries) else 1


if __name__ == "__main__":
    sys.exit(main())
