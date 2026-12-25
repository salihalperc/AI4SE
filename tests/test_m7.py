"""Tests of the M7 analysis on a small synthetic results tree (no real experiment data)."""

from __future__ import annotations

import json
from itertools import product
from pathlib import Path

import numpy as np
import pytest

from mgtg.analysis import m7

B = 4
MUTANTS = [f"solution.x_f__mutmut_{i}" for i in range(1, 5)]
CLOSED, OPEN = ["HumanEval_1", "HumanEval_2", "HumanEval_10"], ["HumanEval_1", "HumanEval_2"]


def scored(killed: set[int], status: str = "ok") -> dict:
    if status == "timeout":
        return {"mutmut_status": "timeout", "ms": None}
    st = {m: "killed" if i in killed else "survived" for i, m in enumerate(MUTANTS, 1)}
    return {"mutmut_status": "ok", "ms": len(killed) / len(MUTANTS), "n_killed": len(killed),
            "n_mutants": len(MUTANTS), "mutant_status": st}


def record(name: str | None, phase="initial", origin="initial", statuses=("accepted",), status="accepted") -> dict:
    kept = status != "rejected"
    return {"final_name": name if kept else None, "phase": phase, "origin": origin, "status": status,
            "n_repairs": len(statuses) - 1, "first_attempt_valid": statuses[0] in ("accepted", "missed_target"),
            "final_valid": kept, "attempts": [{"status": s} for s in statuses]}


def call(purpose="initial_suite", raw="{}", **kw) -> dict:
    return {"purpose": purpose, "raw_output": raw, "kind": "initial", "cached": False, "parsed": {}, "truncated": False,
            "refused": False, "stop_reason": "stop", "input_tokens": 10, "output_tokens": 2, "provider_meta": {}, **kw}


def write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(obj if isinstance(obj, str) else json.dumps(obj))


def edit(path: Path, fn) -> None:
    d = json.loads(path.read_text())
    fn(d)
    write(path, d)


@pytest.fixture
def results(tmp_path: Path) -> Path:
    """Closed: 3 CUTs (one more excluded), open: 2 CUTs, seeds 1-2. M0 kills {1}, M1 {1,2}, M2 {1,2,3};
    mutant 4 is never killed."""
    res = tmp_path / "results"
    exp = res / "experiment"
    write(exp / "selection.json", {"sets": {"S4": [*CLOSED, "HumanEval_39"], "S2": OPEN}})
    kills = {"M0": {1}, "M1": {1, 2}, "M2": {1, 2, 3}}
    cov = {"line_coverage": 1.0, "branch_coverage": None}
    for model, name, subj, cuts in (("closed", "closed_main", "S4", CLOSED), ("open", "open_main", "S2", OPEN)):
        out = exp / name
        excl = ["HumanEval_39"] if model == "closed" else []
        write(out / "manifest.json", {"runs": [{"subjects": subj, "seeds": [1], "exclude_cuts": None},
                                               {"subjects": subj, "seeds": [2], "exclude_cuts": excl}]})
        write(out / "posthoc.csv", "cell\n")
        ledger = []
        for w, (m, s) in product(cuts, [("M0", None), *product(("M1", "M2"), (1, 2))]):
            stem = f"{w}__M0" if m == "M0" else f"{w}__{m}__{model}__s{s}"
            cell = {"method": m, "workspace": w, "cell": stem, "final": scored(kills[m]), "metrics": {"coverage": cov}}
            post = {"cell": stem, "check": "ok", "ms_final_cell": scored(kills[m])["ms"],
                    "ms_final_rebuilt": scored(kills[m])["ms"], "final_reeval": scored(kills[m]), "n_outcome_changes": 0}
            if m != "M0":
                recs = [record("test_a")]
                calls = [call(cached=m == "M2", provider_meta={"spend_id": f"{stem}-0"})]
                if m == "M2":
                    recs.append(record("test_k", "targeting", "kill"))
                    calls.append(call("kill_mutant", provider_meta={"spend_id": f"{stem}-1"}))
                cell.update(model=f"llm-{model}", seed=s, budget={"B": B, "calls_used": len(calls)}, test_records=recs,
                            stop_reason="no_survivors" if m == "M2" else "budget_exhausted",
                            log_dir=f"results/runs/r/{stem}")
                curve = [0.25] + [scored(kills[m])["ms"]] * (B - 1)
                post.update(ms_by_call=curve, auc=sum(curve) / B)
                for r in recs:
                    write(out / "suites" / w / stem / f"{r['final_name']}.py", "def test(): pass\n")
                write(res / "runs" / "r" / stem / "llm_calls.jsonl", "\n".join(map(json.dumps, calls)))
                for c in calls:
                    if not c["cached"]:
                        i = c["provider_meta"]["spend_id"]
                        ledger += [{"event": "pending", "id": i, "worst_case_usd": 1.0},
                                   {"event": "completed", "id": i, "cost_usd": 0.5}]
            write(out / "cells" / f"{stem}.json", cell)
            write(out / "posthoc" / f"{stem}.json", post)
        if model == "closed":
            ledger += [{"event": "pending", "id": "lost", "worst_case_usd": 1.0}]
            write(out / "spend.jsonl", "\n".join(map(json.dumps, ledger)))
            write(out / "cells" / "HumanEval_39__M0.json", {})
    return res


def load(results: Path) -> dict[str, m7.Run]:
    return {"closed": m7.load_run(results, "closed", "closed_main"), "open": m7.load_run(results, "open", "open_main")}


# ---------------------------------------------------------------------------------------------- statistics

def test_rank_biserial_uses_pratt_ranks():
    # |d| = 0, 1, 2, 3 -> ranks 1..4; the zero's rank 1 is dropped: W+ = 2 + 4, W- = 3
    assert m7.rank_biserial(np.array([0, 1, -2, 3]))[0] == pytest.approx((6 - 3) / 9)
    assert m7.rank_biserial(np.array([1, 2]))[0] == 1 and m7.rank_biserial(np.array([-1, -2]))[0] == -1
    assert m7.rank_biserial(np.zeros(3))[0] == 0


def test_paired_test_agrees_with_scipy_and_is_antisymmetric():
    from scipy.stats import wilcoxon
    xs, ys = [0.9, 0.8, 0.5, 0.7, 1.0, 0.6], [0.5, 0.8, 0.6, 0.4, 0.8, 0.55]
    a, b = (dict(enumerate(v)) for v in (xs, ys))
    t, u = m7.paired_test(a, b), m7.paired_test(b, a)
    ref = wilcoxon(np.round(np.array(xs) - np.array(ys), 12), zero_method="pratt")
    assert (t["p"], t["W"]) == (ref.pvalue, ref.statistic)
    assert (t["n"], t["n_positive"], t["n_negative"], t["n_zero"]) == (6, 4, 1, 1)
    assert u["r"] == -t["r"] and u["p"] == pytest.approx(t["p"])
    assert t["ci_low"] <= t["r"] <= t["ci_high"]


def test_paired_test_ignores_float_noise_and_reports_dropped_cuts():
    t = m7.paired_test({"a": 0.1 + 0.2, "b": None, "c": 0.5}, {"a": 0.3, "b": 1.0, "c": 0.5})
    assert (t["n"], t["dropped"], t["n_zero"], t["p"], t["r"]) == (2, ["b"], 2, 1.0, 0.0)
    empty = m7.paired_test({"a": None}, {"a": 1.0})
    assert empty["n"] == 0 and empty["p"] is None
    with pytest.raises(ValueError):
        m7.paired_test({"a": 1.0}, {"b": 1.0})


def test_bootstrap_is_reproducible_and_follows_the_seed():
    d = np.array([0.3, -0.1, 0.2, 0.0, 0.5, -0.4, 0.1])
    assert m7.bootstrap_ci(d) == m7.bootstrap_ci(d)
    assert m7.bootstrap_ci(d, resamples=50, seed=1) != m7.bootstrap_ci(d, resamples=50, seed=2)


def test_preregistered_constants():
    assert (m7.ALPHA, m7.BOOTSTRAP_RESAMPLES, m7.BOOTSTRAP_SEED, m7.CI_PERCENT) == (0.05, 10_000, 20261222, 95)


def test_holm_is_monotone_capped_and_keeps_order():
    assert m7.holm([0.01, 0.04, 0.03, 0.005]) == pytest.approx([0.03, 0.06, 0.06, 0.02])
    assert m7.holm([0.9, 0.8]) == [1.0, 1.0]
    assert m7.holm([None, 0.01]) == pytest.approx([1.0, 0.02])     # an uncomputable test keeps its place


# ------------------------------------------------------------------------------------------- loading, MS, E

def test_load_run_applies_the_last_exclusion_and_all_seeds(results):
    r = load(results)["closed"]
    assert (r.cuts, r.excluded, r.seeds) == (CLOSED, ["HumanEval_39"], [1, 2])
    assert r.kept_excluded_cells == ["HumanEval_39__M0"]


@pytest.mark.parametrize("missing", ["posthoc.csv", "posthoc/HumanEval_2__M1__open__s2.json",
                                     "cells/HumanEval_1__M0.json"])
def test_incomplete_run_is_refused(results, missing, capsys):
    (results / "experiment" / "open_main" / missing).unlink()
    assert m7.main(["--results", str(results)]) == 1
    assert "M7 not run" in capsys.readouterr().out
    assert not (results / "analysis").exists()


def test_logs_outside_results_are_refused(results):
    edit(results / "experiment/open_main/cells/HumanEval_1__M1__open__s1.json", lambda d: d.update(log_dir="elsewhere"))
    with pytest.raises(ValueError, match="outside"):
        load(results)


def test_e_is_shared_by_both_models(results):
    sc = m7.score_all(list(load(results).values()))
    assert sc.equivalent["HumanEval_1"] == {MUTANTS[3]}
    assert sc.ms("open", "HumanEval_1", "M2", 1) == 0.75 and sc.ms("open", "HumanEval_1", "M2", 1, without_e=True) == 1
    # one kill by one open-model suite removes the mutant from E for the closed model too
    edit(results / "experiment/open_main/posthoc/HumanEval_1__M1__open__s2.json",
         lambda d: d.update(final_reeval=scored({1, 4})))
    sc = m7.score_all(list(load(results).values()))
    assert sc.equivalent["HumanEval_1"] == set() and sc.equivalent["HumanEval_2"] == {MUTANTS[3]}
    assert sc.ms("closed", "HumanEval_1", "M2", 1, without_e=True) == 0.75


def test_reevaluated_value_wins_then_stored_then_undefined():
    cell = {"final": scored({1})}
    new = {"check": "MISMATCH", "final_reeval": scored({1, 2})}
    gone = {"check": "NOT_EVALUATED", "final_reeval": scored(set(), "timeout")}
    assert m7.final_result(cell, new) == (new["final_reeval"], "reevaluated")
    assert m7.final_result(cell, gone) == (cell["final"], "stored")
    assert m7.final_result({"final": scored(set(), "timeout")}, gone) == (None, "undefined")


def test_killed_set_maps_statuses_and_rejects_other_mutants():
    st = dict(zip(MUTANTS, ("timeout", "segfault", "no_tests", "suspicious")))
    assert m7.killed_set({"mutant_status": st}, set(MUTANTS)) == {MUTANTS[0], MUTANTS[1], MUTANTS[3]}
    assert m7.killed_set({"mutmut_status": "empty", "n_killed": 0}, set(MUTANTS)) == set()
    with pytest.raises(ValueError):
        m7.killed_set({"mutant_status": {"other": "killed"}}, set(MUTANTS))
    with pytest.raises(ValueError):
        m7.killed_set({"n_killed": 2}, set(MUTANTS))


def test_cut_with_only_equivalent_mutants_is_dropped_without_e(results):
    for p in (results / "experiment").glob("*/posthoc/HumanEval_2__*.json"):
        edit(p, lambda d: d.update(final_reeval=scored(set())))
    runs = load(results)
    tests = m7.comparisons(runs, m7.score_all(list(runs.values())))
    with_e, without_e = tests["RQ1"][1], tests["RQ1"][3]
    assert (with_e["n"], with_e["dropped"]) == (2, [])
    assert (without_e["n"], without_e["dropped"], without_e["dropped_m_minus_e_zero"]) == (1, ["HumanEval_2"], ["HumanEval_2"])


def test_families_and_direction(results):
    runs = load(results)
    tests = m7.comparisons(runs, m7.score_all(list(runs.values())))
    assert [t["comparison"] for t in tests["RQ1"]] == ["M2 vs M1, closed, S3", "M2 vs M1, open, S2"] * 2
    assert [t["n"] for t in tests["RQ3"]] == [2, 2]          # paired on the open model's CUTs
    assert all(t["r"] == 1 for t in tests["RQ1"])            # M2 kills more: positive
    assert all("p_holm" not in t for t in tests["secondary"])


# ------------------------------------------------------------------------------- validity, kills, curves

def test_validity_counts():
    cells = [{"test_records": [
        record("a"), record("b", statuses=("rejected_static", "accepted")),
        record(None, statuses=("original_failed", "original_timeout"), status="rejected"),
        record(None, statuses=("original_failed",), status="rejected"),
        record(None, statuses=("truncated",), status="rejected"),
        record("c", statuses=("missed_target", "original_failed"), status="accepted_missed_target")]}]
    v = m7.validity(cells)
    assert (v["records"], v["first_ast_rejected"], v["first_failed_original"], v["first_no_answer"]) == (6, 1, 2, 1)
    assert (v["first_valid"], v["repaired"], v["kept"]) == (2, 1, 3)
    assert v["repair_success_rate"] == 0.5                   # two invalid tests had a repair, one became valid
    assert (v["final_failed_original"], v["final_no_answer"]) == (2, 1)


def test_kill_attempts_ignore_other_tests():
    cells = [{"test_records": [record("a"), record("k", origin="kill"),
                               record("m", origin="kill", status="accepted_missed_target")]}]
    assert m7.kill_attempts(cells) == {"targets": 2, "killed": 1, "missed": 1, "rejected": 0, "success_rate": 0.5}
    assert m7.kill_attempts([])["success_rate"] is None


def test_curve_leaves_out_cells_with_undefined_points(results):
    edit(results / "experiment/open_main/posthoc/HumanEval_1__M1__open__s1.json",
         lambda d: d.update(ms_by_call=[1.0, None, 1.0, 1.0], auc=None))
    r = load(results)["open"]
    assert m7.mean_curve(r, "M1") == [0.25, 0.5, 0.5, 0.5]
    assert m7.method_stats(r, "M1", m7.score_all([r]))["auc_undefined_cells"] == 1


# ----------------------------------------------------------------------- initial suites, accounting, spend

def test_initial_suite_check_finds_a_changed_test_and_a_changed_answer(results):
    out = results / "experiment/open_main"
    assert m7.initial_suite_check(load(results)["open"])["different"] == []
    stem = "HumanEval_1__M2__open__s1"
    write(out / "suites/HumanEval_1" / stem / "test_a.py", "def test(): assert 1\n")
    write(results / "runs/r/HumanEval_2__M2__open__s2/llm_calls.jsonl", json.dumps(call(raw="other")))
    c = m7.initial_suite_check(load(results)["open"])
    assert (c["pairs"], c["same_suite"], c["same_answer"]) == (4, 3, 3)
    assert [(d["cut"], d["seed"], d["same_answer"], d["same_suite"]) for d in c["different"]] == [
        ("HumanEval_1", 1, True, False), ("HumanEval_2", 2, False, True)]


def test_accounting_splits_stop_reasons_and_flags_lower_bounds(results):
    calls = [call(), call(stop_reason="length", truncated=True, parsed=None),
             call(stop_reason="repeat_limit", truncated=True, parsed=None, input_tokens=None, output_tokens=None),
             call(stop_reason="refusal", refused=True, parsed=None), call(parsed=None),
             call(kind="format_repair", cached=True)]
    write(results / "runs/r/HumanEval_1__M1__open__s1/llm_calls.jsonl", "\n".join(map(json.dumps, calls)))
    runs = load(results)
    sc = m7.score_all(list(runs.values()))
    a = m7.accounting(runs["open"], "M1", sc)
    assert (a["calls"], a["cached"], a["fresh"]) == (9, 1, 8)      # 6 here + 1 in each of the other three cells
    assert a["truncated"] == {"length": 1, "max_tokens": 0, "repeat_limit": 1}
    assert (a["refused"], a["parse_errors"], a["format_repairs"], a["format_repairs_parsed"]) == (1, 1, 1, 1)
    assert (a["input_tokens"], a["calls_without_token_count"], a["tokens_are_lower_bound"]) == (80, 1, True)
    assert m7.accounting(runs["open"], "M2", sc)["tokens_are_lower_bound"] is False


def test_spend_separates_analysed_cells_from_the_rest(results):
    s = m7.spend(load(results)["closed"])
    assert s["by_method"] == {"M1": 3.0, "M2": 3.0}                # 6 cells x 1 fresh call x 0.5; replays are free
    assert s["other_usd"] == 0 and s["ledger"]["unfinished_worst_case_usd"] == 1.0
    assert m7.spend(load(results)["open"]) is None


# --------------------------------------------------------------------------------------------- end to end

def test_main_writes_summary_tables_and_figures(results, capsys):
    before = {p: p.read_bytes() for p in results.rglob("*") if p.is_file()}
    assert m7.main(["--results", str(results)]) == 0
    out = results / "analysis"
    text = (out / "m7_summary.md").read_text()
    for part in ("RQ1 family (4 tests", "RQ3 family (2 tests", "Total E = 3 of 12 mutants", "HumanEval_39__M0", "$6.0000"):
        assert part in text
    names = {p.name for p in out.iterdir()}
    assert {f"fig_{f}.{e}" for f in ("ms_distribution", "ms_vs_calls", "paired_differences") for e in ("png", "pdf")} <= names
    assert json.loads((out / "m7_results.json").read_text())["equivalent"]["total"] == 3
    assert {p: p.read_bytes() for p in before} == before            # inputs are untouched
    from PIL import Image
    with Image.open(out / "fig_ms_vs_calls.png") as im:
        assert im.width == pytest.approx(3.5 * 300, abs=2)


def test_d35_mismatch_is_counted_and_listed(results):
    edit(results / "experiment/open_main/posthoc/HumanEval_1__M1__open__s1.json",
         lambda d: d.update(check="MISMATCH", ms_final_cell=None, n_outcome_changes=2))
    runs = load(results)
    d = m7.d35_checks(runs["open"])
    assert d["per_method"]["M1"] == {"ok": 3, "MISMATCH": 1, "NOT_EVALUATED": 0}
    assert d["outcome_changes"] == [{"cell": "HumanEval_1__M1__open__s1", "mutants": 2}]
    assert "stored —" in m7.render(m7.analyse(runs)[0], [])
