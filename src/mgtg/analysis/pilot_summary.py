"""Cross-seed summary of several finished M5 pilots over the same tasks, from saved files only.

    python -m mgtg.analysis.pilot_summary --pilots results/m5_pilot_v4_s1 results/m5_pilot_v4_s2 \
        results/m5_pilot_v4_s3 --compare-v3 results/m5_pilot_small_v3 --out results/m5_pilot_v4_summary.md

No model calls, no test runs, no mutmut runs. Inputs: each pilot's `cells/*.json` and `manifest.json`, the per-call
logs each cell points to (`log_dir`/llm_calls.jsonl, git-ignored), the earlier pilot given with --compare-v3, and the
census (`results/m2_census.json`) for mutmut timings. Text below MANUAL_MARKER in an existing output is kept.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from mgtg.analysis.pilot_analysis import (MANUAL_MARKER, _table, degeneration_stats, load_calls, load_cells,
                                          ms_text)

TRUNCATED_STOPS = ("length", "max_tokens")
CLOSERS = ("", "}", "]}", "}]}", '"}', '"}]}', '"}}', '"]}', "\n]\n}", "\n    ]\n}", "\n}\n]\n}")
INT_LIST_RE = re.compile(r"\[\s*-?\d+(?:\s*,\s*-?\d+)+\s*\]")


# ------------------------------------------------------------------------------------------ stats

def mean_std(xs: list[float]) -> tuple[float, float | None]:
    """Mean and sample standard deviation (n - 1); std is None for fewer than two values."""
    return statistics.mean(xs), (statistics.stdev(xs) if len(xs) > 1 else None)


def median_iqr(xs: list[float]) -> tuple[float, float, float]:
    """Median, Q1, Q3 (statistics.quantiles, method 'inclusive')."""
    if len(xs) == 1:
        return xs[0], xs[0], xs[0]
    q1, q2, q3 = statistics.quantiles(xs, n=4, method="inclusive")
    return q2, q1, q3


# ---------------------------------------------------------------------------------- kill attempts

def kill_outcomes(m2: dict) -> Counter:
    """targets / killed (accepted) / missed (accepted_missed_target) / rejected, from M2's kill test records."""
    c = Counter()
    for t in m2["test_records"]:
        if t.get("origin") != "kill":
            continue
        c["targets"] += 1
        c[{"accepted": "killed", "accepted_missed_target": "missed"}.get(t["status"], "rejected")] += 1
    return c


# --------------------------------------------------------------------------- suite reconstruction

def finalize_seq(cell: dict, calls: list[dict]) -> dict[int, int]:
    """test seq -> call_seq of the last request that worked on the test (its generating call, or its repair).
    The generator writes a kept file only after the test's last attempt, so the test is in the suite from then on."""
    last: dict[int, int] = {t["seq"]: t["call_seq"] for t in cell["test_records"]}
    for c in calls:
        ctx = c.get("context") or {}
        ts, cs = ctx.get("test_seq"), ctx.get("call_seq")
        if ts in last and cs is not None:
            last[ts] = max(last[ts], cs)
    return last


def budget_units(calls: list[dict]) -> dict[int, int]:
    """call_seq -> budget units used once that request is complete. A format repair is a second request (attempt 2)
    under the same call_seq and costs its own unit (D1), so units can run ahead of call_seq."""
    attempts: dict[int, int] = {}
    for c in calls:
        seq = (c.get("context") or {}).get("call_seq")
        if seq is not None:
            attempts[seq] = max(attempts.get(seq, 1), c.get("attempt") or 1)
    out, total = {}, 0
    for seq in sorted(attempts):
        total += attempts[seq]
        out[seq] = total
    return out


def suite_states(cell: dict, calls: list[dict]) -> list[dict[str, Any]]:
    """Suite after every budget unit 1..calls_used: kept tests whose last request was complete by that unit."""
    fin, unit = finalize_seq(cell, calls), budget_units(calls)
    kept = sorted((unit.get(fin[t["seq"]], fin[t["seq"]]), t["final_name"])
                  for t in cell["test_records"] if t.get("final_name"))
    phase_of = {}
    for c in calls:
        ctx = c.get("context") or {}
        seq = ctx.get("call_seq")
        if seq is not None:
            for u in range(unit.get(seq - 1, 0) + 1, unit[seq] + 1):
                phase_of.setdefault(u, ctx.get("phase"))
    out = []
    for u in range(1, cell["budget"]["calls_used"] + 1):
        names = tuple(n for s, n in kept if s <= u)
        out.append({"after_call": u, "phase": phase_of.get(u), "n_tests": len(names), "tests": names})
    return out


def distinct_states(states: list[dict]) -> list[dict]:
    """The states where the suite changed (first unit with each new non-empty test set)."""
    seen, out = set(), []
    for s in states:
        if s["tests"] and s["tests"] not in seen:
            seen.add(s["tests"])
            out.append(s)
    return out


def reconstruction_checks(cell: dict, states: list[dict]) -> list[tuple[str, Any, Any]]:
    """(what, logged value, reconstructed value) for every count the run itself logged."""
    by_unit = {s["after_call"]: s["n_tests"] for s in states}
    checks = [("final kept tests", len(cell["suite_files"]), by_unit.get(cell["budget"]["calls_used"], 0))]
    for r in cell.get("rounds") or []:
        checks.append((f"round {r['round']} n_tests (before call {r['calls_used_before'] + 1})", r["n_tests"],
                       by_unit.get(r["calls_used_before"], 0)))
    te = cell.get("targeting_end")
    if te:
        checks.append(("targeting_end n_tests", te["n_tests"], by_unit.get(te["calls_used"], 0)))
    return checks


# ------------------------------------------------------------------------------- truncated calls

def truncation_features(raw: str, output_tokens: int | None, cell_raws: list[str]) -> dict[str, Any]:
    """Measurements of one answer cut at the output cap (read from the raw text only)."""
    complete_tests = len(re.findall(r'"target_behavior"\s*:\s*"(?:[^"\\]|\\.)*"\s*}', raw))
    closers = next((s for s in CLOSERS if _parses(raw + s)), None)
    lists = [m.group(0) for m in INT_LIST_RE.finditer(raw)]
    tail_list = re.search(r"\[\s*-?\d+(?:\s*,\s*-?\d+)*\s*,?\s*-?\d*$", raw)
    longest_cell = max((m.group(0) for r in cell_raws for m in INT_LIST_RE.finditer(r)), key=len, default="")
    codes = re.findall(r'"test_code"\s*:\s*"((?:[^"\\]|\\.)*)', raw)
    labels = Counter(degeneration_stats(c.encode().decode("unicode_escape", errors="replace"))["label"] for c in codes)
    cpt = len(raw) / output_tokens if output_tokens else None
    return {"chars": len(raw), "chars_per_token": cpt, "complete_tests": complete_tests,
            "only_closers_missing": closers is not None, "closers": closers,
            "complete_int_lists": len(lists), "longest_list_elems": max((l.count(",") + 1 for l in lists), default=0),
            "cut_inside_int_list": tail_list is not None,
            "cut_list_elems": (tail_list.group(0).count(",") + 1) if tail_list else 0,
            "longest_cell_list_elems": longest_cell.count(",") + 1 if longest_cell else 0,
            "longest_cell_list_tokens_est": (len(longest_cell) / cpt) if (cpt and longest_cell) else None,
            "degeneration_labels": dict(labels)}


def _parses(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except ValueError:
        return False


# ----------------------------------------------------------------------------------------- render

def _f(x: Any, nd: int = 3) -> str:
    return "—" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def build(base: Path, pilots: list[Path], v3: Path | None, census_path: Path) -> str:
    seeds: dict[int, dict] = {}
    for p in pilots:
        cells = load_cells(p)
        seed = {c["seed"] for d in cells.values() for m, c in d.items() if m != "M0"}
        if len(seed) != 1:
            raise ValueError(f"{p}: expected one seed, found {seed}")
        s = seed.pop()
        calls = {(ws, m): load_calls(base, c) for ws, d in cells.items() for m, c in d.items() if m != "M0"}
        sel = json.loads((p / "selection.json").read_text(encoding="utf-8"))
        seeds[s] = {"dir": p, "cells": cells, "calls": calls, "order": [w for w in sel["chosen"] if w in cells]}
    order = seeds[min(seeds)]["order"]
    for s, d in seeds.items():
        if d["order"] != order:
            raise ValueError(f"seed {s}: tasks {d['order']} differ from {order}")
    cid = {ws: seeds[min(seeds)]["cells"][ws]["M0"]["cut_id"] for ws in order}
    S = sorted(seeds)
    census = {r["workspace"]: r for r in json.loads(census_path.read_text(encoding="utf-8"))["cuts"]}

    L = [f"# M5 v4 pilot — summary over seeds {', '.join(map(str, S))}", "",
         "Generated by `python -m mgtg.analysis.pilot_summary --pilots "
         + " ".join(str(seeds[s]["dir"].relative_to(base)) for s in S)
         + (f" --compare-v3 {v3.relative_to(base)}" if v3 else "") + f" --out <this file>`. "
         "No model calls, test runs or mutmut runs: every number is read from these files:", ""]
    for s in S:
        d = seeds[s]
        runs = sorted({c["log_dir"].rsplit("/", 1)[0] for w in order for m, c in d["cells"][w].items() if m != "M0"})
        L.append(f"- seed {s}: `{d['dir'].relative_to(base)}/cells/*.json`; call logs under "
                 + ", ".join(f"`{r}/`" for r in runs))
    if v3:
        L.append(f"- v3 pilot (seed 1, same tasks): `{v3.relative_to(base)}/cells/*.json`")
    L += [f"- census mutmut timings (M0 tests): `{census_path.relative_to(base)}`", "",
          "Per-seed detail (per-mutant tables, kill attempts, rejection reasons): `analysis.md` in each pilot dir.", ""]

    # 1. MS
    L += ["## 1. Mutation score per task and method (mean ± sample std over seeds)", "",
          "MS = killed / all mutants (no equivalence filter, D8). M2 @targeting end = MS measured when M2 stopped "
          "targeting (D27); M2 final = at end of budget. M0 does not depend on the seed.", ""]
    rows = []
    for ws in order:
        for label, get in (("M0", lambda c: c["M0"]["final"]), ("M1", lambda c: c["M1"]["final"]),
                           ("M2 @targeting end", lambda c: c["M2"]["targeting_end"]),
                           ("M2 final", lambda c: c["M2"]["final"])):
            vals = [get(seeds[s]["cells"][ws]) for s in S]
            ms = [v["n_killed"] / v["n_mutants"] for v in vals]
            m, sd = mean_std(ms)
            rows.append([cid[ws], label, *(ms_text(v["n_killed"], v["n_mutants"]) for v in vals), f"{m:.3f}",
                         _f(sd)])
    L += _table(["Task", "Method", *(f"seed {s}" for s in S), "Mean", "Std"], rows) + [""]

    # 2. kill attempts
    L += ["## 2. M2 kill attempts", "",
          "From M2's kill test records: one record per targeted survivor. killed = `accepted` (passes on the original, "
          "fails on its target); missed = `accepted_missed_target` (kept, D3); rejected = no version passed on the "
          "original (or no parse).", ""]
    krows, tot = [], Counter()
    for s in S:
        for ws in order:
            k = kill_outcomes(seeds[s]["cells"][ws]["M2"])
            tot += k
            krows.append([s, cid[ws], k["targets"], k["killed"], k["missed"], k["rejected"]])
    L += _table(["Seed", "Task", "Targets", "Killed", "Missed", "Rejected"], krows) + [""]
    per_seed = {s: sum((kill_outcomes(seeds[s]["cells"][w]["M2"]) for w in order), Counter()) for s in S}
    L += _table(["Seed", "Targets", "Killed", "Missed", "Rejected", "Kill rate"],
                [[s, c["targets"], c["killed"], c["missed"], c["rejected"],
                  f"{c['killed']}/{c['targets']}" + (f" = {c['killed'] / c['targets']:.3f}" if c["targets"] else "")]
                 for s, c in per_seed.items()]
                + [["all", tot["targets"], tot["killed"], tot["missed"], tot["rejected"],
                    f"{tot['killed']}/{tot['targets']} = {tot['killed'] / tot['targets']:.3f}" if tot["targets"] else "—"]])
    if v3:
        prev = load_cells(v3)
        pv = sum((kill_outcomes(prev[w]["M2"]) for w in order if w in prev), Counter())
        s1 = per_seed.get(1, Counter())
        L += ["", "Kill rate v3 vs v4 (v3 was run with seed 1 only; the seed-1 row is the like-for-like comparison):", ""]
        L += _table(["Pilot", "Targets", "Killed", "Missed", "Rejected", "Kill rate"],
                    [["v3, seed 1", pv["targets"], pv["killed"], pv["missed"], pv["rejected"],
                      f"{pv['killed']}/{pv['targets']}"],
                     ["v4, seed 1", s1["targets"], s1["killed"], s1["missed"], s1["rejected"],
                      f"{s1['killed']}/{s1['targets']}"],
                     [f"v4, seeds {S[0]}-{S[-1]}", tot["targets"], tot["killed"], tot["missed"], tot["rejected"],
                      f"{tot['killed']}/{tot['targets']}"]])
    L.append("")

    # 3. calls per phase
    L += ["## 3. Calls per phase", "",
          "From each cell's `calls_per_phase` (every budget unit, repairs included, D1). M2: initial = M1-identical "
          "first suite; targeting = kill calls + their repairs; fallback = M1-style \"more\" calls after every "
          "survivor was targeted (D27).", ""]
    prow = []
    for s in S:
        for ws in order:
            c1, c2 = seeds[s]["cells"][ws]["M1"], seeds[s]["cells"][ws]["M2"]
            p1, p2 = c1["calls_per_phase"], c2["calls_per_phase"]
            prow.append([s, cid[ws], p1.get("initial", 0), p1.get("more", 0), p2.get("initial", 0),
                         p2.get("targeting", 0), p2.get("fallback_more", 0), c2["stop_reason"],
                         c2["targeting_end"]["calls_used"]])
    L += _table(["Seed", "Task", "M1 initial", "M1 more", "M2 initial", "M2 targeting", "M2 fallback", "M2 stop",
                 "M2 calls used at targeting end"], prow)
    tg = sum(r[5] for r in prow)
    fb = sum(r[6] for r in prow)
    L += ["", f"Over all {len(prow)} M2 cells: targeting {tg} calls, fallback {fb} calls, initial "
          f"{sum(r[4] for r in prow)} calls.", ""]

    # 4. wall time
    L += ["## 4. Wall time per cell", "",
          "From each cell's `timing`: wall = measured wall clock (M2 replays M1's initial calls from the cache, so its "
          "wall time is lower than a cold run); uncached = wall time with cache hits counted at their logged latency. "
          "Median and IQR (Q1–Q3, `statistics.quantiles`, inclusive) over cells.", ""]
    trow = []
    for m in ("M0", "M1", "M2"):
        for key in ("wall_clock_s", "uncached_equivalent_s"):
            if m == "M0" and key != "wall_clock_s":
                continue
            for ws in [None, *order]:
                xs = [seeds[s]["cells"][w][m]["timing"][key] for s in S for w in (order if ws is None else [ws])]
                med, q1, q3 = median_iqr(xs)
                trow.append([m, "wall" if key == "wall_clock_s" else "uncached",
                             "all tasks" if ws is None else cid[ws], len(xs), f"{med:.0f}", f"{q1:.0f}–{q3:.0f}",
                             f"{min(xs):.0f}", f"{max(xs):.0f}"])
    L += _table(["Method", "Time", "Cells", "n", "Median s", "IQR s", "Min s", "Max s"], trow) + [""]

    # 5. truncated calls
    L += ["## 5. Calls cut at the output cap (D24/D25)", "",
          "Every request with stop reason `length` / `max_tokens` in the logs of the final cells (cache replays "
          "included as each cell counts them). Measurements from the raw text: complete tests = test objects closed "
          "before the cut; only closers missing = the raw text parses as JSON after appending a short closing "
          "sequence; int lists = integer list literals in the answer; longest list in cell = the longest complete "
          "integer list literal in any answer of the same cell, with its token estimate at this call's chars/token.", ""]
    hrows = []
    for s in S:
        for ws in order:
            for m in ("M1", "M2"):
                cs = seeds[s]["calls"][(ws, m)]
                raws = [c.get("raw_output") or "" for c in cs]
                for c in cs:
                    if c.get("stop_reason") not in TRUNCATED_STOPS:
                        continue
                    f = truncation_features(c.get("raw_output") or "", c.get("output_tokens"), raws)
                    ctx = c.get("context") or {}
                    hrows.append([s, cid[ws], m, ctx.get("call_seq"), ctx.get("phase"), c["purpose"],
                                  c.get("num_predict") or c.get("max_tokens"), c["output_tokens"],
                                  "yes" if c.get("cached") else "no", f["chars"], _f(f["chars_per_token"], 2),
                                  f["complete_tests"], ("yes (" + repr(f["closers"]) + ")") if f["only_closers_missing"] else "no",
                                  f"{f['complete_int_lists']} (longest {f['longest_list_elems']} elems)",
                                  f"yes ({f['cut_list_elems']} elems so far)" if f["cut_inside_int_list"] else "no",
                                  f"{f['longest_cell_list_elems']} elems ≈ {_f(f['longest_cell_list_tokens_est'], 0)} tok",
                                  ", ".join(f"{k}: {v}" for k, v in f["degeneration_labels"].items())])
    L += _table(["Seed", "Task", "Method", "Call seq", "Phase", "Purpose", "Cap", "Output tokens", "Cached", "Chars",
                 "Chars/token", "Complete tests", "Only closers missing", "Int lists", "Cut inside int list",
                 "Longest list in cell", "Degeneration pattern per test_code"], hrows) + [""]
    caps = []
    for s in S:
        for m in ("M1", "M2"):
            for ws in order:
                for c in seeds[s]["calls"][(ws, m)]:
                    caps.append((m, c["purpose"], c.get("num_predict") or c.get("max_tokens"), c.get("output_tokens") or 0,
                                 c.get("stop_reason") in TRUNCATED_STOPS))
    grp = sorted({(m, p) for m, p, *_ in caps})
    crow = []
    for m, p in grp:
        sub = [x for x in caps if x[0] == m and x[1] == p]
        ok = [x[3] for x in sub if not x[4]]
        crow.append([m, p, ", ".join(map(str, sorted({x[2] for x in sub}))), len(sub), sum(x[4] for x in sub),
                     max(ok) if ok else "—", f"{statistics.median(ok):.0f}" if ok else "—"])
    L += ["Output tokens per purpose over all seeds (headroom check for D25):", ""]
    L += _table(["Method", "Purpose", "Cap", "Calls", "Truncated", "Max output tokens (not truncated)",
                 "Median output tokens (not truncated)"], crow) + [""]

    # 6. reconstruction feasibility
    L += ["## 6. Feasibility: reconstruct the suite after every call and evaluate it after the run", "",
          "Reconstruction from saved records only: a kept test enters the suite at the last request that worked on "
          "it (generating call, or its repair; the generator writes the kept file after the last attempt). The "
          "suite after budget unit u = kept files whose last request has call_seq <= u. Checked against every count "
          "the run logged itself (final kept files; M2 round `n_tests` before each mutmut round; `targeting_end`).", ""]
    chk_rows, fail = [], []
    extra = []
    for s in S:
        for ws in order:
            for m in ("M1", "M2"):
                cell, cs = seeds[s]["cells"][ws][m], seeds[s]["calls"][(ws, m)]
                st = suite_states(cell, cs)
                checks = reconstruction_checks(cell, st)
                ok = sum(a == b for _, a, b in checks)
                fail += [f"seed {s} {cid[ws]} {m}: {w} logged {a}, reconstructed {b}" for w, a, b in checks if a != b]
                dist = distinct_states(st)
                final_tests = st[-1]["tests"] if st else ()
                if m == "M1":
                    need = [d for d in dist if d["tests"] != final_tests]
                    label = "M1 (all calls)"
                else:
                    measured = {r["calls_used_before"] for r in cell.get("rounds") or []}
                    te = cell["targeting_end"]["calls_used"]
                    fb = [d for d in dist if d["phase"] == "fallback_more" and d["tests"] != final_tests]
                    tg = [d for d in dist if d["phase"] in ("initial", "targeting") and d["tests"] != final_tests
                          and d["after_call"] not in measured]
                    need = fb
                    label = "M2 fallback"
                    extra.append((s, ws, "M2 targeting (within rounds)", len(tg), cell))
                extra.append((s, ws, label, len(need), cell))
                chk_rows.append([s, cid[ws], m, f"{ok}/{len(checks)}", len(dist),
                                 " → ".join(str(d["n_tests"]) for d in dist)])
    L += _table(["Seed", "Task", "Method", "Checks passed", "Distinct non-empty suites", "Tests per distinct suite"],
                chk_rows) + [""]
    L += ["**Failed checks:** " + "; ".join(fail) if fail else "All reconstruction checks passed.", ""]
    L += ["Extra mutmut runs this would need (distinct suites not equal to the final suite and not already measured "
          "by an M2 round), with two time estimates per run: the census time of the CUT (M0 tests) and the measured "
          "final mutmut time of the same cell (generated suite; `final.mutmut_wall_clock_s`).", ""]
    erow = []
    for s, ws, label, n, cell in extra:
        ct = census[ws]["wall_clock_s"]
        ft = cell["final"]["mutmut_wall_clock_s"]
        erow.append([s, cid[ws], label, n, f"{ct:.1f}", f"{n * ct:.0f}", f"{ft:.1f}", f"{n * ft:.0f}"])
    L += _table(["Seed", "Task", "Part", "Extra runs", "Census s/run", "Extra s (census)", "Cell final s/run",
                 "Extra s (cell)"], erow) + [""]
    cen = [r["wall_clock_s"] for r in census.values()]
    total = sum(cen)
    n_cuts = len(cen)
    by_label = {}
    for _, _, label, n, _ in extra:
        by_label.setdefault(label, []).append(n)
    L += [f"Projection to all {n_cuts} census CUTs × {len(S)} seeds from the census timings (sum over CUTs "
          f"{total:.0f} s per full pass, median {statistics.median(cen):.2f} s per CUT):", ""]
    pj = []
    for label, ns in by_label.items():
        mean_n = statistics.mean(ns)
        pj.append([label, f"{mean_n:.1f}", max(ns), f"{mean_n * total * len(S) / 3600:.2f}",
                   f"{15 * total * len(S) / 3600:.2f}"])
    L += _table(["Part", "Mean extra runs per pilot cell", "Max", "Hours at pilot mean", "Hours at upper bound (B = 15 runs)"],
                pj) + [""]
    ratios = [c["final"]["mutmut_wall_clock_s"] / census[w]["wall_clock_s"]
              for s in S for w in order for m, c in seeds[s]["cells"][w].items() if m != "M0"]
    L += [f"Ratio cell final mutmut time / census time over the {len(ratios)} pilot M1/M2 cells: median "
          f"{statistics.median(ratios):.2f}, min {min(ratios):.2f}, max {max(ratios):.2f}.", ""]
    return "\n".join(L).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pilots", type=Path, nargs="+", required=True)
    ap.add_argument("--compare-v3", type=Path, default=None)
    ap.add_argument("--census", type=Path, default=Path("results/m2_census.json"))
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    base = Path.cwd().resolve()
    text = build(base, [p.resolve() for p in args.pilots], args.compare_v3.resolve() if args.compare_v3 else None,
                 args.census.resolve())
    old = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
    if MANUAL_MARKER in old:
        text = text.rstrip() + "\n\n" + old[old.index(MANUAL_MARKER):]
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {args.out} ({len(text.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
