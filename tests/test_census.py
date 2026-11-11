"""Tests for the mutant census (pure summary + one end-to-end run on toy workspaces)."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from mgtg.mutation import census


def _e(name, n, killed, status="ok"):
    if status == "no_mutants":
        return {"workspace": name, "mutmut_status": status, "wall_clock_s": 0.5, "n_mutants": 0, "n_killed": 0,
                "ms_m0": None, "status_counts": {}}
    if status != "ok":
        return {"workspace": name, "mutmut_status": status, "wall_clock_s": 1.0}
    return {"workspace": name, "mutmut_status": "ok", "wall_clock_s": 0.5, "n_mutants": n, "n_killed": killed,
            "ms_m0": (killed / n) if n else None, "status_counts": {"killed": killed, "survived": n - killed}}


def test_summarize_distribution_and_thresholds():
    entries = [_e("a", 2, 2), _e("b", 6, 5), _e("c", 12, 12), _e("d", 0, 0), _e("x", 0, 0, status="error")]
    s = census.summarize(entries, [5, 10])
    assert s["n_cuts"] == 5 and s["n_mutmut_ok"] == 4 and s["failed_cuts"] == ["x"]
    assert s["mutants_per_cut"] == {"min": 0, "median": 4.0, "mean": 5.0, "max": 12, "total": 20}
    assert s["n_cuts_zero_mutants"] == 1
    assert s["cuts_ms_m0_below_1"] == ["b"]  # d has no mutants -> undefined MS, not "below 1"
    assert s["by_threshold"]["5"] == {"n_cuts_with_at_least_n_mutants": 2, "n_of_those_with_ms_m0_below_1": 1}
    assert s["by_threshold"]["10"] == {"n_cuts_with_at_least_n_mutants": 1, "n_of_those_with_ms_m0_below_1": 0}
    assert s["status_totals"] == {"killed": 19, "survived": 1}
    assert s["mutmut_wall_clock_s_total"] == 3.0


def test_summarize_counts_no_mutants_as_zero_not_failure():
    s = census.summarize([_e("a", 4, 3), _e("z", 0, 0, status="no_mutants")], [1])
    assert s["n_mutmut_failed"] == 0 and s["cuts_zero_mutants"] == ["z"]
    assert s["mutants_per_cut"]["min"] == 0
    assert s["by_threshold"]["1"]["n_cuts_with_at_least_n_mutants"] == 1


def test_summarize_empty():
    s = census.summarize([], [5])
    assert s["mutants_per_cut"]["median"] is None and s["n_cuts"] == 0


SOLUTION = "def add_if_pos(a, b):\n    if a > 0:\n        return a + b\n    return b\n"
TEST = "from solution import add_if_pos\n\ndef test_basic():\n    assert add_if_pos(2, 3) == 5\n"


def test_census_main_end_to_end(tmp_path):
    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text())
    cfg["paths"] = {"workspaces": "workspaces", "results": "results"}
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg))
    for i, test in enumerate([TEST, "def test_fail():\n    assert False\n"]):
        ws = tmp_path / "workspaces" / "humaneval" / f"HumanEval_{i}"
        (ws / "tests_m0").mkdir(parents=True)
        (ws / "solution.py").write_text(SOLUTION)
        (ws / "tests_m0" / "test_reference.py").write_text(test)
    rc = census.main(["--config", str(tmp_path / "config.yaml"), "--thresholds", "1"])
    report = json.loads((tmp_path / "results" / "m2_census.json").read_text())
    assert rc == 1  # HumanEval_1's suite fails on the original -> mutmut error is reported, not hidden
    assert report["summary"]["failed_cuts"] == ["HumanEval_1"]
    ok = report["cuts"][0]
    assert ok["n_mutants"] > 0 and ok["survivors"]
    assert report["summary"]["n_cuts_ms_m0_below_1"] == 1
