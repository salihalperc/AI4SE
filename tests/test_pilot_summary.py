"""Tests for the cross-seed pilot summary (mgtg.analysis.pilot_summary): pure helpers and one build on toy pilot
directories (no LLM, no test runs, no mutmut)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mgtg.analysis import pilot_summary as ps


def test_mean_std_and_median_iqr():
    m, sd = ps.mean_std([1.0, 2.0, 3.0])
    assert m == 2.0 and sd == pytest.approx(1.0)
    assert ps.mean_std([5.0]) == (5.0, None)
    assert ps.median_iqr([1.0, 2.0, 3.0, 4.0, 5.0]) == (3.0, 2.0, 4.0)
    assert ps.median_iqr([7.0]) == (7.0, 7.0, 7.0)


def _rec(seq, call_seq, final_name=None, origin="initial", status="accepted"):
    return {"seq": seq, "call_seq": call_seq, "final_name": final_name, "origin": origin, "status": status}


def test_kill_outcomes_counts_only_kill_records():
    m2 = {"test_records": [_rec(1, 1, "a"), _rec(2, 3, "b", "kill", "accepted"),
                           _rec(3, 4, "c", "kill", "accepted_missed_target"), _rec(4, 5, None, "kill", "rejected"),
                           _rec(5, 6, None, "kill", "no_parse")]}
    c = ps.kill_outcomes(m2)
    assert (c["targets"], c["killed"], c["missed"], c["rejected"]) == (4, 1, 1, 2)


def test_suite_states_place_repaired_tests_at_their_repair_call():
    cell = {"budget": {"calls_used": 4},
            "test_records": [_rec(1, 1, "t1"), _rec(2, 1, "t2"), _rec(3, 1, None), _rec(4, 4, "t4", "more")],
            "suite_files": ["t1.py", "t2.py", "t4.py"],
            "rounds": [{"round": 1, "n_tests": 1, "calls_used_before": 1}],
            "targeting_end": {"n_tests": 2, "calls_used": 3}}
    calls = [{"context": {"call_seq": 1, "phase": "initial"}},
             {"context": {"call_seq": 2, "phase": "initial", "test_seq": 2, "repair": 1}},   # t2 repaired at 2
             {"context": {"call_seq": 3, "phase": "initial", "test_seq": 3, "repair": 1}},   # t3 still dropped
             {"context": {"call_seq": 4, "phase": "fallback_more"}}]
    st = ps.suite_states(cell, calls)
    assert [s["n_tests"] for s in st] == [1, 2, 2, 3]
    assert st[3]["phase"] == "fallback_more"
    assert all(a == b for _, a, b in ps.reconstruction_checks(cell, st))
    assert [s["after_call"] for s in ps.distinct_states(st)] == [1, 2, 4]


def test_reconstruction_checks_report_a_mismatch():
    cell = {"budget": {"calls_used": 1}, "test_records": [_rec(1, 1, "t1")], "suite_files": ["t1.py", "t9.py"]}
    st = ps.suite_states(cell, [])
    assert ps.reconstruction_checks(cell, st) == [("final kept tests", 2, 1)]


def test_truncation_features_on_a_suite_cut_after_the_last_test():
    test = {"test_name": "t", "test_code": "from solution import f\\n\\ndef t():\\n    assert f(9) == [2, 3, 5, 7]",
            "target_behavior": "x"}
    raw = '{"tests": [' + json.dumps(test) + "\n"
    f = ps.truncation_features(raw, 20, [raw])
    assert f["complete_tests"] == 1 and f["only_closers_missing"] and f["closers"] == "]}"
    assert f["complete_int_lists"] == 1 and f["longest_list_elems"] == 4 and not f["cut_inside_int_list"]


def test_truncation_features_on_a_test_cut_inside_a_list():
    raw = '{"test_name": "t", "test_code": "def t():\\n    assert f(9) == [2, 3, 5, 7, 11, 1'
    f = ps.truncation_features(raw, 30, [raw, "[1, 2, 3]"])
    assert f["complete_tests"] == 0 and f["cut_inside_int_list"] and f["cut_list_elems"] == 6
    assert f["longest_cell_list_elems"] == 3 and f["longest_cell_list_tokens_est"] == pytest.approx(9 / (len(raw) / 30))


# ------------------------------------------------------------------------------------------ build

def _write_pilot(root: Path, name: str, seed: int, m1_ms: int) -> Path:
    out = root / name
    (out / "cells").mkdir(parents=True)
    (out / "selection.json").write_text(json.dumps({"chosen": ["HumanEval_1"]}))
    log = f"runs/{name}/HumanEval_1"
    (root / log).mkdir(parents=True)
    calls = [{"purpose": "initial_suite", "kind": "initial", "output_tokens": 100, "num_predict": 2048,
              "stop_reason": "stop", "raw_output": "{}", "context": {"call_seq": 1, "phase": "initial"}},
             {"purpose": "kill_mutant", "kind": "initial", "output_tokens": 50, "num_predict": 1024,
              "stop_reason": "length", "raw_output": '{"analysis": "a", "test": {"test_code": "x = [1, 2',
              "context": {"call_seq": 2, "phase": "targeting"}}]
    (root / log / "llm_calls.jsonl").write_text("\n".join(json.dumps(c) for c in calls))
    final = {"n_killed": 8, "n_mutants": 10, "mutmut_wall_clock_s": 2.0}
    common = {"cut_id": "HumanEval/1", "seed": seed, "log_dir": log, "budget": {"calls_used": 2},
              "suite_files": ["t1.py"], "timing": {"wall_clock_s": 10.0 * seed, "uncached_equivalent_s": 11.0 * seed}}
    recs = [_rec(1, 1, "t1"), _rec(2, 2, None, "kill", "rejected")]
    cells = {
        "M0": {"cut_id": "HumanEval/1", "seed": None, "final": final, "timing": {"wall_clock_s": 1.0}},
        "M1": {**common, "final": {**final, "n_killed": m1_ms}, "test_records": recs[:1],
               "calls_per_phase": {"initial": 1, "more": 1}},
        "M2": {**common, "final": final, "test_records": recs, "calls_per_phase": {"initial": 1, "targeting": 1},
               "stop_reason": "budget_exhausted", "rounds": [{"round": 1, "n_tests": 1, "calls_used_before": 1}],
               "targeting_end": {"n_tests": 1, "calls_used": 2, "n_killed": 8, "n_mutants": 10}},
    }
    for m, c in cells.items():
        (out / "cells" / f"HumanEval_1__{m}.json").write_text(json.dumps(c))
    return out


def test_build_from_toy_pilots(tmp_path: Path):
    pilots = [_write_pilot(tmp_path, f"p{s}", s, 6 + s) for s in (1, 2)]
    census = tmp_path / "census.json"
    census.write_text(json.dumps({"cuts": [{"workspace": "HumanEval_1", "wall_clock_s": 1.0}]}))
    text = ps.build(tmp_path, pilots, pilots[0], census)
    assert "| HumanEval/1 | M1 | 7/10 = 0.700 | 8/10 = 0.800 | 0.750 | 0.071 |" in text
    assert "| all | 2 | 0 | 0 | 2 | 0/2 = 0.000 |" in text
    assert "All reconstruction checks passed." in text
    assert "| 1 | HumanEval/1 | M2 | 2 | targeting | kill_mutant | 1024 | 50 |" in text


def test_build_rejects_pilots_over_different_tasks(tmp_path: Path):
    a = _write_pilot(tmp_path, "a", 1, 7)
    b = _write_pilot(tmp_path, "b", 2, 7)
    (b / "selection.json").write_text(json.dumps({"chosen": ["HumanEval_1", "HumanEval_2"]}))
    (b / "cells" / "HumanEval_2__M0.json").write_text((b / "cells" / "HumanEval_1__M0.json").read_text())
    census = tmp_path / "census.json"
    census.write_text(json.dumps({"cuts": []}))
    with pytest.raises(ValueError):
        ps.build(tmp_path, [a, b], None, census)
