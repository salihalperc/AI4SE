"""M7: final analysis of the main experiment (closed_main on S64, open_main on S20), from saved files only.

    python -m mgtg.analysis.m7                       # reads results/, writes results/analysis/

No model calls, no test runs, no mutmut runs. Read (all below results/): experiment/selection.json and, per run,
manifest.json, cells/*.json, posthoc.csv, posthoc/*.json, suites/ (initial-suite check), spend.jsonl (closed model)
and the per-call logs each cell points to (runs/.../llm_calls.jsonl). Written: m7_summary.md (every table),
m7_results.json, per_cut.csv, equivalent.csv and the figures (PNG 300 dpi + PDF).

Rules implemented:
- Analysed CUTs = the run's subject set in selection.json minus `exclude_cuts` of its last invocation (D36). The
  analysis refuses to start unless every planned cell has a cell file and a post-hoc file.
- Final MS = the re-evaluated value (D35). If the re-evaluation gave no MS (NOT_EVALUATED) the stored result is used
  and counted; if both are missing the seed is left out of that CUT's mean and counted.
- E (D8) = mutants of a CUT that survive every final suite of every method, model and seed, including M0. It is one
  set per CUT over BOTH runs, so CUTs outside S20 rest on the closed model and M0 only. MS without E = K / (M - E).
- Statistics: D37 (constants below, pre-registered). Everything is computed on per-CUT means over the seeds.
  Differences are rounded to 12 decimals first, so that float noise in a mean creates no false non-zero
  difference and breaks no tie.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np
from scipy.stats import rankdata, wilcoxon

from mgtg.analysis.pilot_analysis import short_id
from mgtg.analysis.pilot_summary import kill_outcomes, median_iqr
from mgtg.experiment.metrics import ledger_records, load_calls
from mgtg.llm.base import REFUSAL_STOP_REASONS, TRUNCATED_STOP_REASONS
from mgtg.llm.spend import summarize

# D37, pre-registered 2026-12-22. Do not change after results are known.
ALPHA = 0.05
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20261222
CI_PERCENT = 95
DIFF_DECIMALS = 12

KILLED = frozenset({"killed", "timeout", "segfault", "suspicious"})   # D7
METHODS = ("M0", "M1", "M2")
GENERATED = ("M1", "M2")
MODELS = ("closed", "open")
NO_ANSWER = ("no_parse", "truncated", "refused")     # attempt statuses of a request that yielded no test


class IncompleteRun(RuntimeError):
    """A planned cell or its post-hoc evaluation is missing."""


# ------------------------------------------------------------------------------------------------ loading

@dataclass
class Run:
    model: str                       # "closed" | "open"
    name: str
    out: Path
    cuts: list[str]                  # analysed workspaces, selection order
    excluded: list[str]
    seeds: list[int]
    llm: str
    cells: dict[tuple[str, str, int | None], dict]    # (workspace, method, seed) -> cell
    post: dict[tuple[str, str, int | None], dict]
    calls: dict[tuple[str, str, int | None], list[dict]]
    kept_excluded_cells: list[str]

    def keys(self, method: str) -> list[tuple[str, str, int | None]]:
        return [(w, method, s) for w in self.cuts for s in ([None] if method == "M0" else self.seeds)]


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _inside(results: Path, path: Path) -> Path:
    """`path`, refused if it is not below results/."""
    if not path.resolve().is_relative_to(results.resolve()):
        raise ValueError(f"{path} is outside {results}")
    return path


def load_run(results: Path, model: str, name: str) -> Run:
    out = results / "experiment" / name
    invocations = _json(out / "manifest.json")["runs"]
    last = invocations[-1]
    excluded = list(last.get("exclude_cuts") or [])
    subjects = _json(results / "experiment" / "selection.json")["sets"][last["subjects"]]
    cuts = [c for c in subjects if c not in excluded]
    seeds = sorted({s for i in invocations for s in i["seeds"]})
    if not (out / "posthoc.csv").is_file():
        raise IncompleteRun(f"{out / 'posthoc.csv'} is missing: the post-hoc run has not finished")
    cells, post, calls, missing = {}, {}, {}, []
    for w in cuts:
        for m in METHODS:
            for s in ([None] if m == "M0" else seeds):
                stem = f"{w}__M0" if m == "M0" else f"{w}__{m}__{model}__s{s}"
                cp, pp = out / "cells" / f"{stem}.json", out / "posthoc" / f"{stem}.json"
                absent = [str(p.relative_to(out)) for p in (cp, pp) if not p.is_file()]
                if absent:
                    missing += absent
                    continue
                key = (w, m, s)
                cells[key], post[key] = _json(cp), _json(pp)
                if m != "M0":
                    log = _inside(results, results.parent / cells[key]["log_dir"] / "llm_calls.jsonl")
                    if not log.is_file():
                        missing.append(str(log))
                        continue
                    calls[key] = load_calls(log)
    if missing:
        raise IncompleteRun(f"{name}: {len(missing)} files missing, e.g. {missing[:5]}")
    llms = sorted({c["model"] for k, c in cells.items() if k[1] != "M0"})
    if len(llms) != 1:
        raise ValueError(f"{name}: expected one model, found {llms}")
    kept = sorted(p.stem for p in (out / "cells").glob("*.json") if p.stem.split("__")[0] in excluded)
    return Run(model, name, out, cuts, excluded, seeds, llms[0], cells, post, calls, kept)


# ----------------------------------------------------------------------------------------- final MS and E (D8)

def final_result(cell: dict, post: dict) -> tuple[dict | None, str]:
    """(scored final suite, source). Source: 'reevaluated' (D35), 'stored' (no re-evaluated MS) or 'undefined'."""
    if post["check"] != "NOT_EVALUATED":
        return post["final_reeval"], "reevaluated"
    if cell["final"].get("mutant_status"):
        return cell["final"], "stored"
    return None, "undefined"


def killed_set(final: dict, universe: set[str]) -> set[str]:
    """Mutants the suite kills. An empty suite has no statuses and kills nothing."""
    st = final.get("mutant_status") or {}
    if not st:
        if final.get("n_killed"):
            raise ValueError("a suite with kills has no per-mutant statuses")
        return set()
    if set(st) != universe:
        raise ValueError(f"mutants differ from the M0 run: {sorted(set(st) ^ universe)[:5]}")
    return {m for m, s in st.items() if s in KILLED}


@dataclass
class Scores:
    universe: dict[str, set[str]]                         # workspace -> all mutants
    killed: dict[tuple[str, str, str, int | None], set[str] | None]   # (model, workspace, method, seed)
    source: dict[tuple[str, str, str, int | None], str]
    equivalent: dict[str, set[str]]
    suites: dict[str, Counter]                            # workspace -> final suites per model behind E

    def ms(self, model: str, w: str, method: str, seed: int | None, without_e: bool = False) -> float | None:
        k = self.killed[(model, w, method, seed)]
        m = len(self.universe[w]) - (len(self.equivalent[w]) if without_e else 0)
        return None if k is None or m == 0 else len(k) / m


def score_all(runs: list[Run]) -> Scores:
    universe: dict[str, set[str]] = {}
    for r in runs:
        for w in r.cuts:
            f, _ = final_result(r.cells[(w, "M0", None)], r.post[(w, "M0", None)])
            u = set((f or {}).get("mutant_status") or {})
            if not u:
                raise ValueError(f"{r.name} {w}: M0 has no per-mutant statuses")
            if universe.setdefault(w, u) != u:
                raise ValueError(f"{w}: the runs have different mutants")
    killed, source = {}, {}
    ever: dict[str, set[str]] = {w: set() for w in universe}
    suites: dict[str, Counter] = {w: Counter() for w in universe}
    for r in runs:
        for key, cell in r.cells.items():
            w, m, s = key
            f, src = final_result(cell, r.post[key])
            k = None if f is None else killed_set(f, universe[w])
            killed[(r.model, w, m, s)], source[(r.model, w, m, s)] = k, src
            if k is not None:
                ever[w] |= k
                suites[w][r.model] += 1
    return Scores(universe, killed, source, {w: universe[w] - ever[w] for w in universe}, suites)


# --------------------------------------------------------------------------------------------- per-CUT means

def seed_mean(values: Iterable[float | None]) -> float | None:
    xs = [v for v in values if v is not None]
    return statistics.fmean(xs) if xs else None


def per_cut(run: Run, method: str, value: Callable[[tuple[str, str, int | None]], float | None]) -> dict[str, float | None]:
    seeds = [None] if method == "M0" else run.seeds
    return {w: seed_mean(value((w, method, s)) for s in seeds) for w in run.cuts}


def describe(values: Iterable[float | None]) -> dict[str, Any]:
    xs = [v for v in values if v is not None]
    if not xs:
        return {"n": 0, "mean": None, "median": None, "q1": None, "q3": None, "iqr": None}
    med, q1, q3 = median_iqr(xs)
    return {"n": len(xs), "mean": statistics.fmean(xs), "median": med, "q1": q1, "q3": q3, "iqr": q3 - q1}


# ---------------------------------------------------------------------------------------- statistics (D37)

def rank_biserial(d: np.ndarray) -> np.ndarray:
    """Matched-pairs rank-biserial correlation per row, on Pratt ranks: |d| is ranked with the zeros, then the
    zeros' ranks are dropped. r = (W+ - W-) / (W+ + W-). A row with only zeros has no direction: r = 0."""
    d = np.atleast_2d(np.asarray(d, dtype=float))
    ranks = rankdata(np.abs(d), axis=1)
    plus, minus = (ranks * (d > 0)).sum(axis=1), (ranks * (d < 0)).sum(axis=1)
    total = plus + minus
    return np.divide(plus - minus, total, out=np.zeros_like(total), where=total > 0)


def bootstrap_ci(d: np.ndarray, resamples: int = BOOTSTRAP_RESAMPLES, seed: int = BOOTSTRAP_SEED) -> tuple[float, float]:
    """Percentile interval of the rank-biserial correlation; CUTs (pairs) are resampled with replacement."""
    d = np.asarray(d, dtype=float)
    idx = np.random.default_rng(seed).integers(0, len(d), size=(resamples, len(d)))
    tail = (100 - CI_PERCENT) / 2
    lo, hi = np.percentile(rank_biserial(d[idx]), [tail, 100 - tail])
    return float(lo), float(hi)


def paired_test(a: dict[str, float | None], b: dict[str, float | None]) -> dict[str, Any]:
    """Two-sided paired Wilcoxon signed-rank test (Pratt) of a - b over the CUTs defined in both."""
    if set(a) != set(b):
        raise ValueError("the two samples cover different CUTs")
    used = [w for w in a if a[w] is not None and b[w] is not None]
    dropped = [w for w in a if w not in set(used)]
    out: dict[str, Any] = {"n": len(used), "dropped": dropped, "n_positive": 0, "n_negative": 0, "n_zero": 0,
                           "mean_a": None, "mean_b": None, "mean_diff": None, "median_diff": None, "W": None,
                           "p": None, "r": None, "ci_low": None, "ci_high": None}
    if not used:
        return out
    x, y = np.array([a[w] for w in used]), np.array([b[w] for w in used])
    d = np.round(x - y, DIFF_DECIMALS)
    out.update(n_positive=int((d > 0).sum()), n_negative=int((d < 0).sum()), n_zero=int((d == 0).sum()),
               mean_a=float(x.mean()), mean_b=float(y.mean()), mean_diff=float(d.mean()),
               median_diff=float(np.median(d)), r=float(rank_biserial(d)[0]))
    if np.any(d != 0):
        res = wilcoxon(d, zero_method="pratt", alternative="two-sided")
        out.update(W=float(res.statistic), p=float(res.pvalue))
    else:
        out.update(W=0.0, p=1.0)      # no difference anywhere: the statistic is undefined, nothing to reject
    out["ci_low"], out["ci_high"] = bootstrap_ci(d)
    return out


def holm(ps: list[float | None]) -> list[float]:
    """Holm-adjusted p-values. A test that could not be computed keeps its place in the family with p = 1."""
    filled = [1.0 if p is None else p for p in ps]
    order = sorted(range(len(filled)), key=lambda i: filled[i])
    out, running = [1.0] * len(filled), 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(filled) - rank) * filled[i]))
        out[i] = running
    return out


def comparisons(runs: dict[str, Run], sc: Scores) -> dict[str, list[dict[str, Any]]]:
    """The two pre-registered families and, outside them, the secondary AUC comparisons (unadjusted p)."""
    def ms(model: str, method: str, without_e: bool = False, cuts: list[str] | None = None):
        r = runs[model]
        v = per_cut(r, method, lambda k: sc.ms(model, *k, without_e=without_e))
        return v if cuts is None else {w: v[w] for w in cuts}

    def auc(model: str, method: str):
        return per_cut(runs[model], method, lambda k: runs[model].post[k].get("auc"))

    def row(name: str, metric: str, a: dict, b: dict) -> dict[str, Any]:
        t = paired_test(a, b)
        t["dropped_m_minus_e_zero"] = [w for w in t["dropped"] if metric == "MS without E"
                                       and len(sc.universe[w]) == len(sc.equivalent[w])]
        return {"comparison": name, "metric": metric, **t}

    s_open = runs["open"].cuts
    outside = [w for w in s_open if w not in runs["closed"].cuts]
    if outside:
        raise ValueError(f"open-model CUTs without closed-model cells: {outside}")
    label = {m: f"{m}, S{len(runs[m].cuts)}" for m in MODELS}
    rq1 = [row(f"M2 vs M1, {label[m]}", metric, ms(m, "M2", e), ms(m, "M1", e))
           for metric, e in (("final MS", False), ("MS without E", True)) for m in MODELS]
    rq3 = [row(f"closed vs open, {m}, S{len(s_open)}", "final MS", ms("closed", m, cuts=s_open), ms("open", m))
           for m in ("M2", "M1")]
    for family in (rq1, rq3):
        for t, p in zip(family, holm([t["p"] for t in family])):
            t["p_holm"], t["significant"] = p, p < ALPHA
    secondary = [row(f"M2 vs M1, {label[m]}", "AUC", auc(m, "M2"), auc(m, "M1")) for m in MODELS]
    return {"RQ1": rq1, "RQ3": rq3, "secondary": secondary}


# ------------------------------------------------------------------------------- validity, kills, early stops

def _rate(a: float, b: float) -> float | None:
    return a / b if b else None


def validity(cells: list[dict]) -> dict[str, Any]:
    """Counts over test records. A request that yielded no test (`no_answer`) is one record, as in cells.csv."""
    c: Counter = Counter()
    for cell in cells:
        for t in cell["test_records"]:
            c["records"] += 1
            first = t["attempts"][0]["status"]
            c["first_ast_rejected"] += first == "rejected_static"
            c["first_failed_original"] += first.startswith("original_")
            c["first_no_answer"] += first in NO_ANSWER
            c["first_valid"] += t["first_attempt_valid"]
            invalid_with_repair = not t["first_attempt_valid"] and t["n_repairs"] > 0
            c["invalid_repair_tried"] += invalid_with_repair
            c["repaired"] += t["final_valid"] and not t["first_attempt_valid"]
            c["kept"] += t["status"] != "rejected"
            if t["status"] == "rejected":
                last = t["attempts"][-1]["status"]
                c["final_ast_rejected"] += last == "rejected_static"
                c["final_failed_original"] += last.startswith("original_")
                c["final_no_answer"] += last in NO_ANSWER
    n = c["records"]
    out: dict[str, Any] = dict(c)
    for k in ("invalid_repair_tried", "final_ast_rejected", "final_failed_original", "final_no_answer"):
        out[k] = c[k]                                      # present also when zero
    for k in ("first_ast_rejected", "first_failed_original", "first_no_answer", "first_valid", "repaired", "kept"):
        out[k] = c[k]
        out[f"{k}_rate"] = _rate(c[k], n)
    out["repair_success_rate"] = _rate(c["repaired"], c["invalid_repair_tried"])
    return out


def kill_attempts(cells: list[dict]) -> dict[str, Any]:
    c = sum((kill_outcomes(x) for x in cells), Counter())
    return {**{k: c[k] for k in ("targets", "killed", "missed", "rejected")}, "success_rate": _rate(c["killed"], c["targets"])}


def method_stats(run: Run, method: str, sc: Scores) -> dict[str, Any]:
    keys = run.keys(method)
    cells = [run.cells[k] for k in keys]
    cov = lambda name: describe(per_cut(run, method, lambda k: run.cells[k]["metrics"]["coverage"].get(name)).values())
    out: dict[str, Any] = {
        "cuts": len(run.cuts), "cells": len(cells),
        "ms": describe(per_cut(run, method, lambda k: sc.ms(run.model, *k)).values()),
        "ms_without_e": describe(per_cut(run, method, lambda k: sc.ms(run.model, *k, without_e=True)).values()),
        "line_coverage": cov("line_coverage"), "branch_coverage": cov("branch_coverage"),
        "ms_source": dict(Counter(sc.source[(run.model, *k)] for k in keys)),
    }
    if method == "M0":
        return out
    out["calls_used"] = describe(per_cut(run, method, lambda k: run.cells[k]["budget"]["calls_used"]).values())
    out["calls_used_total"] = sum(c["budget"]["calls_used"] for c in cells)
    out["stop_reasons"] = dict(sorted(Counter(c["stop_reason"] for c in cells).items()))
    out["early_stops"] = out["stop_reasons"].get("no_survivors", 0)
    out["validity"] = validity(cells)
    out["auc"] = describe(per_cut(run, method, lambda k: run.post[k].get("auc")).values())
    out["auc_undefined_cells"] = sum(run.post[k].get("auc") is None for k in keys)
    out["curve"] = mean_curve(run, method)
    if method == "M2":
        out["kill_attempts"] = kill_attempts(cells)
    return out


def mean_curve(run: Run, method: str) -> list[float]:
    """Mean over CUTs of the per-CUT seed means of MS after u calls. A cell with an undefined point is left out
    completely, so the same cells stand behind every point."""
    def full(k):
        ms = run.post[k]["ms_by_call"]
        return None if any(v is None for v in ms) else ms
    lengths = {len(run.post[k]["ms_by_call"]) for k in run.keys(method)}
    if len(lengths) != 1:
        raise ValueError(f"{run.name}: curves of different lengths {lengths}")
    cuts = []
    for w in run.cuts:
        seeds = [c for c in (full((w, method, s)) for s in run.seeds) if c is not None]
        if seeds:
            cuts.append([statistics.fmean(p) for p in zip(*seeds)])
    return [statistics.fmean(p) for p in zip(*cuts)]


# ------------------------------------------------------------------------------------- D35, initial suites

def d35_checks(run: Run) -> dict[str, Any]:
    out: dict[str, Any] = {"per_method": {}, "not_ok": [], "outcome_changes": []}
    for m in METHODS:
        c = Counter(run.post[k]["check"] for k in run.keys(m))
        out["per_method"][m] = {k: c[k] for k in ("ok", "MISMATCH", "NOT_EVALUATED")}
        for k in run.keys(m):
            p = run.post[k]
            if p["check"] != "ok":
                out["not_ok"].append({"cell": p["cell"], "check": p["check"], "stored": p["ms_final_cell"],
                                      "reevaluated": p["ms_final_rebuilt"],
                                      "reeval_status": p["final_reeval"].get("mutmut_status")})
            if p.get("n_outcome_changes"):
                out["outcome_changes"].append({"cell": p["cell"], "mutants": p["n_outcome_changes"]})
    return out


def initial_suite(run: Run, key: tuple[str, str, int | None]) -> dict[str, str]:
    """Kept tests of the initial phase: final name -> test code (from the run's suite copy)."""
    cell = run.cells[key]
    d = run.out / "suites" / cell["workspace"] / cell["cell"]
    return {t["final_name"]: (d / f"{t['final_name']}.py").read_text(encoding="utf-8")
            for t in cell["test_records"] if t["phase"] == "initial" and t.get("final_name")}


def initial_suite_check(run: Run) -> dict[str, Any]:
    """Do M1 and M2 start from the same suite? Compared per CUT and seed: the model's answer(s) to the initial
    request and the kept tests of the initial phase (names and code)."""
    def answers(k):
        return [c["raw_output"] for c in run.calls[k] if c["purpose"] == "initial_suite"]
    out: dict[str, Any] = {"pairs": 0, "same_suite": 0, "same_answer": 0, "empty_suites": 0, "different": []}
    for w in run.cuts:
        for s in run.seeds:
            k1, k2 = (w, "M1", s), (w, "M2", s)
            a, b = initial_suite(run, k1), initial_suite(run, k2)
            same_answer, same_suite = answers(k1) == answers(k2), a == b
            out["pairs"] += 1
            out["same_answer"] += same_answer
            out["same_suite"] += same_suite
            out["empty_suites"] += not a and not b
            if not (same_answer and same_suite):
                out["different"].append({"cut": w, "seed": s, "same_answer": same_answer, "same_suite": same_suite,
                                         "tests_m1": len(a), "tests_m2": len(b)})
    return out


# ---------------------------------------------------------------------------------------- LLM accounting

def accounting(run: Run, method: str | None, sc: Scores) -> dict[str, Any]:
    keys = [k for m in (GENERATED if method is None else (method,)) for k in run.keys(m)]
    calls = [c for k in keys for c in run.calls[k]]
    fresh = [c for c in calls if not c["cached"]]
    unknown = [c for c in calls if c["input_tokens"] is None or c["output_tokens"] is None]
    tok = lambda cs, f: sum(c[f] or 0 for c in cs)
    unparsed = [c for c in calls if c["parsed"] is None]
    fr = [c for c in calls if c["kind"] == "format_repair"]
    refused = [c for c in calls if c["stop_reason"] in REFUSAL_STOP_REASONS]
    # kills of the cells with a defined final MS (D9 costs are per killed mutant, summed over cells)
    done = [k for k in keys if sc.killed[(run.model, *k)] is not None]
    kills = sum(len(sc.killed[(run.model, *k)]) for k in done)
    done_calls = [c for k in done for c in run.calls[k]]
    return {
        "calls": len(calls), "cached": len(calls) - len(fresh), "fresh": len(fresh),
        "budget_units": sum(run.cells[k]["budget"]["calls_used"] for k in keys),
        "truncated": {r: sum(c["stop_reason"] == r for c in calls) for r in TRUNCATED_STOP_REASONS},
        "refused": len(refused), "refused_by_purpose": dict(sorted(Counter(c["purpose"] for c in refused).items())),
        "timeouts": sum(c["stop_reason"] == "timeout" for c in calls),
        "parse_errors": sum(not c["truncated"] and not c["refused"] and c["stop_reason"] != "timeout" for c in unparsed),
        "format_repairs": len(fr), "format_repairs_parsed": sum(c["parsed"] is not None for c in fr),
        "input_tokens": tok(calls, "input_tokens"), "output_tokens": tok(calls, "output_tokens"),
        "fresh_input_tokens": tok(fresh, "input_tokens"), "fresh_output_tokens": tok(fresh, "output_tokens"),
        "calls_without_token_count": len(unknown), "tokens_are_lower_bound": bool(unknown),
        "killed": kills, "calls_per_killed": _rate(len(done_calls), kills),
        "tokens_per_killed": _rate(tok(done_calls, "input_tokens") + tok(done_calls, "output_tokens"), kills),
    }


def spend(run: Run) -> dict[str, Any] | None:
    """USD from the run's ledger: the whole ledger, and the part of it that the analysed cells caused."""
    path = run.out / "spend.jsonl"
    if not path.is_file():
        return None
    records = ledger_records(path)
    cost = {r["id"]: r.get("cost_usd") for r in records if r.get("event") == "completed"}
    out: dict[str, Any] = {"ledger": summarize(records), "by_method": {}, "calls_without_ledger_cost": 0}
    for m in GENERATED:
        usd = 0.0
        for k in run.keys(m):
            for c in run.calls[k]:
                if c["cached"]:
                    continue
                v = cost.get((c.get("provider_meta") or {}).get("spend_id"))
                out["calls_without_ledger_cost"] += v is None
                usd += v or 0.0
        out["by_method"][m] = usd
    out["analysed_usd"] = sum(out["by_method"].values())
    out["other_usd"] = out["ledger"]["actual_usd"] - out["analysed_usd"]
    return out


# ------------------------------------------------------------------------------------------------ analysis

def analyse(runs: dict[str, Run]) -> tuple[dict[str, Any], Scores]:
    sc = score_all([runs[m] for m in MODELS])
    res: dict[str, Any] = {"models": {}, "tests": comparisons(runs, sc)}
    for m in MODELS:
        r = runs[m]
        acc = {("all" if x is None else x): accounting(r, x, sc) for x in (*GENERATED, None)}
        usd = spend(r)
        if usd:
            for x in GENERATED:
                acc[x]["usd"], acc[x]["usd_per_killed"] = usd["by_method"][x], _rate(usd["by_method"][x], acc[x]["killed"])
            acc["all"]["usd"] = usd["analysed_usd"]
            acc["all"]["usd_per_killed"] = _rate(usd["analysed_usd"], acc["all"]["killed"])
        res["models"][m] = {
            "run": r.name, "llm": r.llm, "cuts": len(r.cuts), "seeds": r.seeds, "excluded": r.excluded,
            "kept_excluded_cells": r.kept_excluded_cells,
            "methods": {x: method_stats(r, x, sc) for x in METHODS}, "d35": d35_checks(r),
            "initial_suites": initial_suite_check(r), "accounting": acc, "spend": usd,
        }
    res["equivalent"] = {
        "total": sum(map(len, sc.equivalent.values())), "mutants": sum(map(len, sc.universe.values())),
        "cuts_with_e": sum(bool(e) for e in sc.equivalent.values()),
        "per_cut": {w: {"mutants": len(sc.universe[w]), "e": len(sc.equivalent[w]),
                        "suites": {m: sc.suites[w][m] for m in MODELS}, "names": sorted(sc.equivalent[w], key=_mutant_key)}
                    for w in sorted(sc.universe, key=_cut_key)},
    }
    return res, sc


def _cut_key(w: str) -> tuple[str, int]:
    m = re.fullmatch(r"(.*?)_?(\d+)", w)
    return (m.group(1), int(m.group(2))) if m else (w, 0)


_mutant_key = _cut_key


def per_cut_rows(runs: dict[str, Run], sc: Scores) -> list[dict[str, Any]]:
    rows = []
    for m in MODELS:
        r = runs[m]
        for method in METHODS:
            raw = per_cut(r, method, lambda k: sc.ms(m, *k))
            noe = per_cut(r, method, lambda k: sc.ms(m, *k, without_e=True))
            auc = per_cut(r, method, lambda k: r.post[k].get("auc"))
            for w in r.cuts:
                rows.append({"model": m, "cut": w, "method": method, "mutants": len(sc.universe[w]),
                             "E": len(sc.equivalent[w]), "ms": raw[w], "ms_without_e": noe[w], "auc": auc[w],
                             "seeds_defined": sum(sc.killed[(m, *k)] is not None for k in r.keys(method) if k[0] == w)})
    return rows


# ------------------------------------------------------------------------------------------------- figures

GREYS = {"M1": "#969696", "M2": "#404040"}                          # lines
BOX_GREYS = {"M0": "#f0f0f0", "M1": "#d9d9d9", "M2": "#b0b0b0"}    # light, so the black median stays visible


def _pyplot():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.size": 8, "axes.titlesize": 8, "axes.labelsize": 8, "xtick.labelsize": 7,
                         "ytick.labelsize": 7, "legend.fontsize": 7, "pdf.fonttype": 42, "axes.linewidth": 0.6,
                         "axes.spines.top": False, "axes.spines.right": False})
    return plt


def _save(plt, fig, out: Path, name: str) -> list[str]:
    fig.tight_layout(pad=0.4)
    for ext in ("png", "pdf"):
        fig.savefig(out / f"{name}.{ext}", dpi=300)       # no bbox="tight": the width stays 3.5 in
    plt.close(fig)
    return [f"{name}.png", f"{name}.pdf"]


def figures(runs: dict[str, Run], res: dict[str, Any], sc: Scores, out: Path) -> list[str]:
    plt = _pyplot()
    title = {m: f"{runs[m].llm} ({len(runs[m].cuts)} CUTs)" for m in MODELS}
    written = []

    fig, axes = plt.subplots(2, 1, figsize=(3.5, 3.6), sharex=True)
    rng = np.random.default_rng(0)                         # horizontal jitter of the points only
    for ax, m in zip(axes, MODELS):
        data = [[v for v in per_cut(runs[m], x, lambda k: sc.ms(m, *k)).values() if v is not None] for x in METHODS]
        boxes = ax.boxplot(data, orientation="horizontal", widths=0.6, showfliers=False, patch_artist=True,
                           medianprops={"color": "black", "linewidth": 1.6}, boxprops={"linewidth": 0.6},
                           whiskerprops={"linewidth": 0.6}, capprops={"linewidth": 0.6})
        for patch, x in zip(boxes["boxes"], METHODS):
            patch.set_facecolor(BOX_GREYS[x])
        for i, xs in enumerate(data, 1):
            ax.scatter(xs, i + rng.uniform(-0.2, 0.2, len(xs)), s=7, facecolor="white", edgecolor="black",
                       linewidth=0.4, zorder=3)
        ax.set_yticks(range(1, len(METHODS) + 1), METHODS)
        ax.invert_yaxis()
        ax.set_title(title[m], loc="left")
    axes[-1].set_xlabel("Final mutation score (per-CUT mean over seeds)")
    written += _save(plt, fig, out, "fig_ms_distribution")

    fig, axes = plt.subplots(2, 1, figsize=(3.5, 3.6), sharex=True)
    for ax, m in zip(axes, MODELS):
        for x, style, marker in (("M1", "--", "o"), ("M2", "-", "s")):
            ys = res["models"][m]["methods"][x]["curve"]
            ax.plot(range(1, len(ys) + 1), ys, style, marker=marker, color=GREYS[x], markersize=3.5, linewidth=1.4, label=x)
        ax.grid(axis="y", linewidth=0.3, color="#d9d9d9")
        ax.set_title(title[m], loc="left")
        ax.set_ylabel("Mean MS")
        ax.legend(frameon=False, loc="lower right")
    axes[-1].set_xlabel("LLM calls used")
    axes[-1].set_xticks(range(1, len(ys) + 1, 2))
    written += _save(plt, fig, out, "fig_ms_vs_calls")

    fig, axes = plt.subplots(2, 1, figsize=(3.5, 3.6), sharey=True)
    for ax, m in zip(axes, MODELS):
        a, b = (per_cut(runs[m], x, lambda k: sc.ms(m, *k)) for x in ("M2", "M1"))
        d = sorted((round(a[w] - b[w], DIFF_DECIMALS) for w in a if a[w] is not None and b[w] is not None), reverse=True)
        pos = range(1, len(d) + 1)
        ax.vlines(pos, 0, d, color="#969696", linewidth=0.8)
        face = ["#404040" if v > 0 else "white" for v in d]
        ax.scatter(pos, d, s=9, c=face, edgecolor="black", linewidth=0.5, zorder=3)
        ax.axhline(0, color="black", linewidth=0.6)
        ax.set_title(title[m], loc="left")
        ax.set_ylabel("MS(M2) − MS(M1)")
        ax.xaxis.get_major_locator().set_params(integer=True)
    axes[-1].set_xlabel("CUTs, sorted by difference (filled: M2 higher)")
    written += _save(plt, fig, out, "fig_paired_differences")
    return written


# ------------------------------------------------------------------------------------------------- summary

def _f(x: Any, nd: int = 3) -> str:
    if x is None:
        return "—"
    if isinstance(x, bool):
        return "yes" if x else "no"
    return f"{x:.{nd}f}" if isinstance(x, float) else str(x)


def _p(p: float | None) -> str:
    return "—" if p is None else f"{p:.2e}" if p < 0.001 else f"{p:.4f}"


def _table(head: list[str], rows: Iterable[Iterable[Any]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head),
            *("| " + " | ".join(_f(c) for c in r) + " |" for r in rows), ""]


def _share(d: dict[str, Any], k: str, denom: str = "records") -> str:
    return f"{d[k]}/{d[denom]} ({_f(_rate(d[k], d[denom]))})"


def _counts(d: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in d.items()) or "none"


def _test_table(rows: list[dict[str, Any]], adjusted: bool) -> list[str]:
    head = ["Comparison", "Metric", "n used", "Dropped", "of these M−E=0", "Mean A", "Mean B", "Mean diff",
            "Median diff", "+ / − / 0", "W", "p"] + (["p (Holm)", f"p (Holm) < {ALPHA}"] if adjusted else []) + \
           ["r", f"{CI_PERCENT}% CI of r"]
    body = []
    for t in rows:
        body.append([t["comparison"], t["metric"], t["n"], len(t["dropped"]), len(t["dropped_m_minus_e_zero"]),
                     t["mean_a"], t["mean_b"], t["mean_diff"], t["median_diff"],
                     f"{t['n_positive']} / {t['n_negative']} / {t['n_zero']}", _f(t["W"], 1), _p(t["p"]),
                     *([_p(t["p_holm"]), t["significant"]] if adjusted else []), t["r"],
                     "—" if t["ci_low"] is None else f"[{t['ci_low']:.3f}, {t['ci_high']:.3f}]"])
    out = _table(head, body)
    for t in rows:
        if t["dropped"]:
            out += [f"Dropped in \"{t['comparison']}, {t['metric']}\": {', '.join(t['dropped'])}.", ""]
    return out


def render(res: dict[str, Any], figs: list[str]) -> str:
    M = res["models"]
    each = [(m, x, M[m]["methods"][x]) for m in MODELS for x in METHODS]
    gen = [(m, x, M[m]["methods"][x]) for m in MODELS for x in GENERATED]
    L = ["# M7 — analysis of the main experiment", "",
         "Written by `python -m mgtg.analysis.m7` from files below `results/` only. Do not edit: a new run overwrites it.",
         "", "## 0. Data", ""]
    L += _table(["Model", "LLM", "Run", "CUTs", "Seeds", "Excluded CUTs (D36)"],
                [[m, M[m]["llm"], M[m]["run"], M[m]["cuts"], ", ".join(map(str, M[m]["seeds"])),
                  ", ".join(M[m]["excluded"]) or "none"] for m in MODELS])
    for m in MODELS:
        if M[m]["kept_excluded_cells"]:
            L += [f"Cells of excluded CUTs kept on disk but used nowhere below, except in the ledger total ({m}; reason in "
                  f"`docs/STATUS.md`, D36): {', '.join(M[m]['kept_excluded_cells'])}.", ""]
    L += ["All means, medians and IQRs are over CUTs; each CUT enters with its mean over the seeds. IQR = Q3 − Q1 "
          "(inclusive quantiles).", "", "## 1. Methods", "", "### Final mutation score (D30, re-evaluated per D35)", ""]
    ms_rows = []
    for m, x, d in each:
        for label, key in (("with E", "ms"), ("without E", "ms_without_e")):
            v = d[key]
            ms_rows.append([m, x, label, v["n"], v["mean"], v["median"], v["q1"], v["q3"], v["iqr"]])
    L += _table(["Model", "Method", "MS", "n CUTs", "Mean", "Median", "Q1", "Q3", "IQR"], ms_rows)
    L += ["\"With E\" = K / M; \"without E\" = K / (M − E), D8. M0 does not depend on the model; its rows differ only by the "
          "CUT set. Comparisons with M0 are descriptive (D37).", "", "Source of the final MS per cell:", ""]
    L += _table(["Model", "Method", "Re-evaluated", "Stored (re-evaluation gave none)", "Undefined (left out)"],
                [[m, x, *(d["ms_source"].get(k, 0) for k in ("reevaluated", "stored", "undefined"))] for m, x, d in each])
    L += ["### Coverage of the final suites", ""]
    cov_rows = []
    for m, x, d in each:
        for label in ("line_coverage", "branch_coverage"):
            v = d[label]
            cov_rows.append([m, x, label.split("_")[0], v["n"], v["mean"], v["median"], v["iqr"]])
    L += _table(["Model", "Method", "Coverage", "n CUTs", "Mean", "Median", "IQR"], cov_rows)
    L += ["CUTs without branches have no branch coverage and are left out of it.", "", "### Budget use", ""]
    L += _table(["Model", "Method", "Cells", "Calls used, total", "Mean per CUT", "Median", "IQR", "Early stops (no_survivors)",
                 "Stop reasons"],
                [[m, x, d["cells"], d["calls_used_total"], d["calls_used"]["mean"], d["calls_used"]["median"],
                  d["calls_used"]["iqr"], d["early_stops"], _counts(d["stop_reasons"])] for m, x, d in gen])
    L += ["### Validity of generated tests (RQ2)", "",
          "Denominator: test records. A request that yielded no usable answer is one record (\"no answer\").", ""]
    L += _table(["Model", "Method", "Records", "First attempt: AST-rejected", "failed on original", "no answer", "valid",
                 "Repaired", "Repaired / invalid with a repair", "Kept"],
                [[m, x, v["records"], _share(v, "first_ast_rejected"), _share(v, "first_failed_original"),
                  _share(v, "first_no_answer"), _share(v, "first_valid"), _share(v, "repaired"),
                  _share(v, "repaired", "invalid_repair_tried"), _share(v, "kept")]
                 for m, x, v in ((m, x, d["validity"]) for m, x, d in gen)])
    L += ["Last status of the tests that were dropped:", ""]
    L += _table(["Model", "Method", "AST-rejected", "Failed on original", "No answer"],
                [[m, x, *(d["validity"][k] for k in ("final_ast_rejected", "final_failed_original", "final_no_answer"))]
                 for m, x, d in gen])
    L += ["\"Failed on original\" covers every way of not passing on the original code (failure, error, timeout). Kept "
          "includes M2 tests that missed their target (D3).", "", "### M2 kill attempts", "",
          "One attempt = one targeted mutant (its repair included). Missed = passes on the original, kept, target survives.", ""]
    L += _table(["Model", "Targets", "Killed", "Missed", "Rejected", "Success rate"],
                [[m, k["targets"], k["killed"], k["missed"], k["rejected"], k["success_rate"]]
                 for m, k in ((m, M[m]["methods"]["M2"]["kill_attempts"]) for m in MODELS)])
    L += ["## 2. Statistical tests (D37)", "",
          f"Two-sided paired Wilcoxon signed-rank test on per-CUT seed means, zero_method=\"pratt\", alpha {ALPHA}. r = "
          f"matched-pairs rank-biserial correlation on the same Pratt ranks; {CI_PERCENT}% percentile bootstrap CI, "
          f"{BOOTSTRAP_RESAMPLES} resamples over CUTs, seed {BOOTSTRAP_SEED}. A is the first-named side: r > 0 means A is higher. "
          "A CUT is dropped if either side is undefined. p-values: scipy's default method (exact for small samples without "
          "ties or zeros, else the normal approximation without continuity correction).", "", f"### RQ1 family ({len(res['tests']['RQ1'])} tests, Holm)", ""]
    L += _test_table(res["tests"]["RQ1"], True)
    L += [f"### RQ3 family ({len(res['tests']['RQ3'])} tests, Holm)", ""] + _test_table(res["tests"]["RQ3"], True)
    L += ["## 3. AUC of MS vs calls (D30, secondary)", "",
          "AUC = mean of MS after calls 1..B; after an early stop the last value is carried forward.", ""]
    L += _table(["Model", "Method", "n CUTs", "Mean", "Median", "IQR", "Cells without AUC"],
                [[m, x, d["auc"]["n"], d["auc"]["mean"], d["auc"]["median"], d["auc"]["iqr"], d["auc_undefined_cells"]]
                 for m, x, d in gen])
    L += ["Outside both families: p-values are not adjusted.", ""] + _test_table(res["tests"]["secondary"], False)
    L += ["Mean MS after each call:", ""]
    n = max(len(d["curve"]) for _, _, d in gen)
    L += _table(["Calls", *(f"{m} {x}" for m, x, _ in gen)],
                [[u + 1, *(d["curve"][u] if u < len(d["curve"]) else None for _, _, d in gen)] for u in range(n)])
    e = res["equivalent"]
    L += ["## 4. Possibly equivalent mutants (E, D8)", "",
          f"Total E = {e['total']} of {e['mutants']} mutants, in {e['cuts_with_e']} of {len(e['per_cut'])} CUTs. E is one set per "
          "CUT over all final suites of both models and M0. CUTs without open-model suites rest on fewer suites, so their E is "
          "more likely to contain killable mutants.", ""]
    L += _table(["CUT", "Mutants", "E", "Final suites (closed run)", "Final suites (open run)", "Mutants in E"],
                [[w, d["mutants"], d["e"], d["suites"]["closed"], d["suites"]["open"],
                  ", ".join(short_id(x) for x in d["names"]) or "—"] for w, d in e["per_cut"].items()])
    L += ["## 5. D35 re-evaluation", ""]
    L += _table(["Model", "Method", "ok", "MISMATCH", "NOT_EVALUATED"],
                [[m, x, *M[m]["d35"]["per_method"][x].values()] for m in MODELS for x in METHODS])
    for m in MODELS:
        for b in M[m]["d35"]["not_ok"]:
            L.append(f"- {b['cell']}: {b['check']}, stored {_f(b['stored'])}, re-evaluated {_f(b['reevaluated'])} "
                     f"(mutmut status {b['reeval_status']})")
        ch = M[m]["d35"]["outcome_changes"]
        L.append(f"- {m}: cells with changed mutant outcomes: {len(ch)}"
                 + (" (" + ", ".join(f"{c['cell']}: {c['mutants']}" for c in ch) + ")" if ch else ""))
    L += ["", "A MISMATCH with stored \"—\" means the run itself had no final MS for that cell.", "",
          "## 6. LLM accounting", "", "Analysed cells only. Cached = replayed from the response cache; replays count as calls and "
          "keep their original token counts.", ""]
    acc = [(m, x, M[m]["accounting"][x]) for m in MODELS for x in (*GENERATED, "all")]
    L += _table(["Model", "Method", "Calls", "Fresh", "Cached", *(f"Truncated: {r}" for r in TRUNCATED_STOP_REASONS), "Refused",
                 "Timeouts", "Parse errors", "Format repairs", "of these parsed"],
                [[m, x, a["calls"], a["fresh"], a["cached"], *a["truncated"].values(), a["refused"], a["timeouts"],
                  a["parse_errors"], a["format_repairs"], a["format_repairs_parsed"]] for m, x, a in acc])
    L += ["Parse errors: answers that did not match the schema, without truncated and refused ones. Refusals by purpose: "
          + "; ".join(f"{m} {_counts(M[m]['accounting']['all']['refused_by_purpose'])}" for m in MODELS) + ".", ""]
    lb = lambda a, v: ("≥ " if a["tokens_are_lower_bound"] else "") + _f(v, 1)
    L += _table(["Model", "Method", "Input tokens", "Output tokens", "Fresh input", "Fresh output", "Calls without token count"],
                [[m, x, *(lb(a, a[k]) for k in ("input_tokens", "output_tokens", "fresh_input_tokens", "fresh_output_tokens")),
                  a["calls_without_token_count"]] for m, x, a in acc])
    L += ["≥ marks a lower bound: some calls reported no token count (D39).", "", "Cost per killed mutant (D9), summed over cells:", ""]
    L += _table(["Model", "Method", "Killed (sum over cells)", "Calls / killed", "Tokens / killed", "USD", "USD / killed"],
                [[m, x, a["killed"], a["calls_per_killed"], lb(a, a["tokens_per_killed"]), _f(a.get("usd"), 4),
                  _f(a.get("usd_per_killed"), 6)] for m, x, a in acc])
    L += ["USD covers fresh calls only. M2 replays M1's initial call from the cache, so its USD is lower than that of a "
          "stand-alone M2 run.", ""]
    for m in MODELS:
        s = M[m]["spend"]
        if s:
            g = s["ledger"]
            L += [f"Ledger of {M[m]['run']}: {g['requests_sent']} requests sent, {g['completed']} completed, "
                  f"${g['actual_usd']:.4f} actual cost, plus ${g['unfinished_worst_case_usd']:.4f} worst case of requests without a "
                  f"completed line. Analysed cells: ${s['analysed_usd']:.4f}; excluded CUTs and interrupted attempts: "
                  f"${s['other_usd']:.4f}. Fresh calls without a ledger cost: {s['calls_without_ledger_cost']}.", ""]
    L += ["## 7. Do M1 and M2 share the initial suite?", ""]
    ini = [(m, M[m]["initial_suites"]) for m in MODELS]
    L += _table(["Model", "CUT × seed pairs", "Same model answer", "Same kept suite", "of these both empty", "Shared for every pair"],
                [[m, i["pairs"], i["same_answer"], i["same_suite"], i["empty_suites"], not i["different"]] for m, i in ini])
    for m, i in ini:
        L += [f"- {m} {d['cut']} seed {d['seed']}: same answer {_f(d['same_answer'])}, same suite {_f(d['same_suite'])}, "
              f"{d['tests_m1']} tests in M1, {d['tests_m2']} in M2" for d in i["different"]]
    L += ["", "## 8. Figures", ""] + [f"- `{f}`" for f in figs]
    return "\n".join(L).rstrip() + "\n"


# ---------------------------------------------------------------------------------------------------- main

def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", type=Path, default=Path("results"))
    ap.add_argument("--closed-run", default="closed_main")
    ap.add_argument("--open-run", default="open_main")
    args = ap.parse_args(argv)
    results = args.results.resolve()
    try:
        runs = {"closed": load_run(results, "closed", args.closed_run), "open": load_run(results, "open", args.open_run)}
    except IncompleteRun as exc:
        print(f"M7 not run: {exc}")
        return 1
    res, sc = analyse(runs)
    out = results / "analysis"
    out.mkdir(exist_ok=True)
    figs = figures(runs, res, sc, out)
    _write_csv(out / "per_cut.csv", per_cut_rows(runs, sc))
    _write_csv(out / "equivalent.csv", [{"cut": w, "mutants": d["mutants"], "E": d["e"], "names": " ".join(d["names"])}
                                        for w, d in res["equivalent"]["per_cut"].items()])
    (out / "m7_results.json").write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "m7_summary.md").write_text(render(res, figs), encoding="utf-8")
    print(f"wrote {out / 'm7_summary.md'}, m7_results.json, per_cut.csv, equivalent.csv and {len(figs)} figure files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
