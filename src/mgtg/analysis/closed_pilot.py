"""Closed-model pilot report: M2 kill rate against other pilots, paid cost per cell, full-run cost projection.

    python -m mgtg.analysis.closed_pilot --out results/m5_pilot_haiku_s1 \
        --compare results/m5_pilot_v4_s1 results/m5_pilot_v4_s2 results/m5_pilot_v4_s3 \
        --mutant HumanEval_64 solution.x_vowels_count__mutmut_2

Reads only saved files: <pilot>/cells/*.json, <out>/spend.jsonl, the `llm_calls.jsonl` of each M1/M2 cell of
<out> (joined to the ledger by `provider_meta.spend_id`), <out>/selection.json and the census. No model calls,
no test runs. Writes <out>/closed_pilot.md and <out>/closed_pilot.json.

Kill rate: per M2 cell, targeted = survivors M2 sent a kill-mutant call for; "accepted" = the kill test passed on
the original and failed on its target at validation; "killed in final run" = the target's status in M2's final
mutmut run is a killed status (D7), whichever test killed it (kill test or a later fallback-more test).

Projection: mean paid cost per task x seed (M1 + M2, live calls only: cache replays cost nothing) times the
number of task x seed cells. Size-adjusted variant: cost per census mutant of the pilot tasks times the mean
census mutant count of the target set. Both are reported; neither is a measurement.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

KILLED_STATUSES = ("killed", "timeout", "segfault", "suspicious")   # D7


def _cells(pilot: Path, method: str) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((pilot / "cells").glob(f"*__{method}.json"))]


def kill_rate(pilot: Path) -> dict[str, Any]:
    tasks = []
    for c in _cells(pilot, "M2"):
        status = c["final"]["mutant_status"]
        kills = [r for r in c["test_records"] if r["origin"] == "kill"]
        tasks.append({"task": c["cut_id"], "model": c.get("model"), "targeted": len(c.get("targeted", {})),
                      "accepted": sum(r["status"] == "accepted" for r in kills),
                      "missed_target": sum(r["status"] == "accepted_missed_target" for r in kills),
                      "killed_in_final_run": sum(status.get(m) in KILLED_STATUSES for m in c.get("targeted", {}))})
    tot = {k: sum(t[k] for t in tasks) for k in ("targeted", "accepted", "missed_target", "killed_in_final_run")}
    models = sorted({t["model"] for t in tasks if t["model"]})
    return {"pilot": str(pilot), "models": models, "tasks": tasks, "total": tot}


def mutant_history(pilots: list[Path], workspace: str, mutant: str) -> list[dict[str, Any]]:
    rows = []
    for pilot in pilots:
        for m in ("M0", "M1", "M2"):
            p = pilot / "cells" / f"{workspace}__{m}.json"
            if p.exists():
                c = json.loads(p.read_text(encoding="utf-8"))
                rows.append({"pilot": str(pilot), "method": m, "model": c.get("model", "-"),
                             "status": c["final"]["mutant_status"].get(mutant),
                             "targeted": mutant in c.get("targeted", {})})
    return rows


def cell_costs(base: Path, out: Path) -> dict[str, Any]:
    recs = [json.loads(l) for l in (out / "spend.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    done = {r["id"]: r for r in recs if r["event"] == "completed"}
    sent = {r["id"] for r in recs if r["event"] == "pending"}
    cells, matched, refusals = [], set(), []
    for method in ("M1", "M2"):
        for c in _cells(out, method):
            path = base / c["log_dir"] / "llm_calls.jsonl"
            calls = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
            live = [x for x in calls if not x.get("cached")]
            ids = [(x.get("provider_meta") or {}).get("spend_id") for x in live]
            missing = [i for i in ids if i not in done]
            if missing:
                raise ValueError(f"{c['cut_id']} {method}: {len(missing)} live call(s) without a completed ledger entry")
            matched |= set(ids)
            refusals += [{"task": c["cut_id"], "method": method, "call_seq": x["context"].get("call_seq"),
                          "purpose": x["purpose"], "kind": x["kind"], "output_tokens": x["output_tokens"],
                          "warnings": x.get("warnings", [])} for x in calls if x.get("stop_reason") == "refusal"]
            cells.append({"task": c["cut_id"], "workspace": c["cut_id"].replace("/", "_"), "method": method,
                          "calls": len(calls), "cached": len(calls) - len(live), "paid": len(live),
                          "input_tokens": sum(done[i]["input_tokens"] for i in ids),
                          "output_tokens": sum(done[i]["output_tokens"] for i in ids),
                          "usd": sum(done[i]["cost_usd"] for i in ids)})
    return {"cells": cells, "ledger_sent": len(sent), "ledger_completed": len(done),
            "ledger_usd": sum(r["cost_usd"] for r in done.values()),
            "ledger_unmatched": len(set(done) - matched), "refusals": refusals}


def projection(costs: dict[str, Any], census: dict, candidates: list[str], dev: list[str], n_seeds: int) -> dict[str, Any]:
    per_task: dict[str, float] = {}
    for c in costs["cells"]:
        per_task[c["workspace"]] = per_task.get(c["workspace"], 0.0) + c["usd"]
    n_mut = {r["workspace"]: r["n_mutants"] for r in census["cuts"]}
    pilot_ws = sorted(per_task)
    mean_task = statistics.fmean(per_task.values())
    usd_per_mutant = sum(per_task.values()) / sum(n_mut[w] for w in pilot_ws)
    sets = {"subset_minus_dev": [w for w in candidates if w not in dev], "all": sorted(n_mut)}
    out = {"per_task_usd": per_task, "pilot_mean_mutants": statistics.fmean(n_mut[w] for w in pilot_ws),
           "mean_usd_per_task_seed": mean_task, "usd_per_census_mutant": usd_per_mutant,
           "pilot_task_mutants": {w: n_mut[w] for w in pilot_ws}, "n_seeds": n_seeds, "targets": {}}
    for name, ws in sets.items():
        mean_mut = statistics.fmean(n_mut[w] for w in ws)
        out["targets"][name] = {"n_tasks": len(ws), "mean_mutants": mean_mut,
                                "usd_unadjusted": mean_task * len(ws) * n_seeds,
                                "usd_mutant_scaled": usd_per_mutant * mean_mut * len(ws) * n_seeds}
    return out


def _t(head: list[str], rows: list[list[Any]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + \
           ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]


def _rate(a: int, n: int) -> str:
    return f"{a}/{n} ({100 * a / n:.0f}%)" if n else f"{a}/0"


def render(rep: dict[str, Any]) -> str:
    L = [f"# Closed-model pilot report ({rep['out']})", "",
         f"Generated by `python -m mgtg.analysis.closed_pilot`. Saved files only; no model calls, no test runs.", "",
         "## M2 kill rate", "",
         "targeted = survivors M2 sent a kill call for; accepted = kill test failed on its target at validation; "
         "killed in final run = target killed in M2's final mutmut run, by any test.", ""]
    rows = []
    for k in rep["kill_rates"]:
        t = k["total"]
        rows.append([k["pilot"], ", ".join(k["models"]), t["targeted"], _rate(t["accepted"], t["targeted"]),
                     t["missed_target"], _rate(t["killed_in_final_run"], t["targeted"]),
                     "; ".join(f"{x['task']} {x['accepted']}/{x['targeted']} ({x['killed_in_final_run']})" for x in k["tasks"])])
    L += _t(["Pilot", "Model", "Targeted", "Accepted", "Missed target", "Killed in final run",
             "Per task: accepted/targeted (killed in final run)"], rows) + [""]
    if rep.get("mutant"):
        mu = rep["mutant"]
        L += [f"## {mu['workspace']} · {mu['mutant']} across pilots", ""]
        L += _t(["Pilot", "Method", "Model", "Status", "Targeted by M2"],
                [[r["pilot"], r["method"], r["model"], r["status"], "yes" if r["targeted"] else ""] for r in mu["rows"]]) + [""]
    c = rep["costs"]
    L += ["## Paid cost per cell (spend.jsonl joined to the call logs)", "",
          f"Ledger: {c['ledger_sent']} requests sent, {c['ledger_completed']} completed, ${c['ledger_usd']:.4f}; "
          f"completed entries not matched to a live call of a cell: {c['ledger_unmatched']}.", ""]
    L += _t(["Task", "Method", "Calls", "Cache replays", "Paid", "Input tokens", "Output tokens", "USD"],
            [[x["task"], x["method"], x["calls"], x["cached"], x["paid"], f"{x['input_tokens']:,}",
              f"{x['output_tokens']:,}", f"${x['usd']:.4f}"] for x in c["cells"]]) + [""]
    if c["refusals"]:
        L += [f"Calls with stop reason `refusal`: {len(c['refusals'])}: " + "; ".join(
            f"{r['task']} {r['method']} call {r['call_seq']} {r['purpose']} ({r['kind']}, {r['output_tokens']} output "
            f"tokens, {', '.join(r['warnings']) or 'no warning'})" for r in c["refusals"]) + ".", ""]
    p = rep["projection"]
    L += ["## Cost per task x seed and projection", ""]
    L += _t(["Task", "Census mutants", "M1 + M2 USD"],
            [[w, p["pilot_task_mutants"][w], f"${u:.4f}"] for w, u in sorted(p["per_task_usd"].items())]) + [""]
    L += [f"Mean per task x seed: ${p['mean_usd_per_task_seed']:.4f}; per census mutant: "
          f"${p['usd_per_census_mutant']:.5f} (pilot tasks: mean {p['pilot_mean_mutants']:.2f} mutants).", ""]
    L += _t(["Target", "Tasks", "Seeds", "Mean census mutants", "Unadjusted USD", "Mutant-scaled USD"],
            [[name, t["n_tasks"], p["n_seeds"], f"{t['mean_mutants']:.2f}", f"${t['usd_unadjusted']:.2f}",
              f"${t['usd_mutant_scaled']:.2f}"] for name, t in p["targets"].items()]) + [""]
    L += ["Caveats: three development tasks, one seed. Calls per cell are fixed by B for M1 and, through the D27 "
          "fallback, for M2 unless M2 finds no survivors (then it stops early and costs little), so cost tracks prompt "
          "size and answer length more than mutant count; the mutant-scaled figure is a rough lower variant, not a "
          "fit. Cache replays (M2 initial = M1 initial) are free and excluded."]
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True, help="closed-model pilot dir")
    ap.add_argument("--compare", type=Path, nargs="*", default=[], help="other pilot dirs for the kill-rate table")
    ap.add_argument("--mutant", nargs=2, metavar=("WORKSPACE", "MUTANT"), default=None)
    ap.add_argument("--census", type=Path, default=Path("results/m2_census.json"))
    ap.add_argument("--dev", nargs="*", default=["HumanEval_64", "HumanEval_32", "HumanEval_96"])
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--base", type=Path, default=Path("."))
    args = ap.parse_args(argv)
    base = args.base.resolve()
    rel = lambda p: p if p.is_absolute() else base / p   # noqa: E731
    out = rel(args.out)
    pilots = [out] + [rel(p) for p in args.compare]
    costs = cell_costs(base, out)
    census = json.loads(rel(args.census).read_text(encoding="utf-8"))
    selection = json.loads((out / "selection.json").read_text(encoding="utf-8"))
    rep: dict[str, Any] = {"out": str(args.out), "kill_rates": [kill_rate(p) for p in pilots], "costs": costs,
                           "projection": projection(costs, census, selection["candidates"], args.dev, args.seeds)}
    for k in rep["kill_rates"]:
        k["pilot"] = str(Path(k["pilot"]).relative_to(base)) if Path(k["pilot"]).is_relative_to(base) else k["pilot"]
    if args.mutant:
        rows = mutant_history(pilots, *args.mutant)
        for r in rows:
            r["pilot"] = str(Path(r["pilot"]).relative_to(base)) if Path(r["pilot"]).is_relative_to(base) else r["pilot"]
        rep["mutant"] = {"workspace": args.mutant[0], "mutant": args.mutant[1], "rows": rows}
    (out / "closed_pilot.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    text = render(rep)
    (out / "closed_pilot.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
