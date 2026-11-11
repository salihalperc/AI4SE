"""End-to-end test of the M2 pilot script on two toy workspaces."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from mgtg.mutation import pilot

SOLUTION = "def add_if_pos(a, b):\n    if a > 0:\n        return a + b\n    return b\n"
TEST = "from solution import add_if_pos\n\ndef test_basic():\n    assert add_if_pos(2, 3) == 5\n"


def _repo(tmp_path: Path, n_ws: int) -> Path:
    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text())
    cfg["paths"] = {"workspaces": "workspaces", "results": "results"}
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg))
    for i in range(n_ws):
        ws = tmp_path / "workspaces" / "humaneval" / f"HumanEval_{i}"
        (ws / "tests_m0").mkdir(parents=True)
        (ws / "solution.py").write_text(SOLUTION)
        (ws / "tests_m0" / "test_reference.py").write_text(TEST)
    return tmp_path / "config.yaml"


def test_pilot_writes_reports_with_consistent_results(tmp_path, capsys):
    cfg = _repo(tmp_path, 2)
    rc = pilot.main(["--config", str(cfg), "--n", "2", "--cross-check-killed", "1"])
    assert rc == 0
    report = json.loads((tmp_path / "results" / "m2_pilot.json").read_text())
    tool = json.loads((tmp_path / "results" / "mutation_tool.json").read_text())
    assert report["summary"]["n_workspaces"] == 2
    assert report["summary"]["all_repeat_runs_stable"] is True
    assert report["summary"]["all_single_mutant_checks_agree"] is True
    ws0 = report["workspaces"][0]
    assert ws0["n_killed"] == sum(m["outcome"] == "killed" for m in ws0["mutants"])
    assert ws0["n_mutants"] == len(ws0["mutants"])
    assert ws0["single_mutant_cross_check"]["checks"][0]["mutant"] == "<original>"
    assert tool["version"] == report["versions"]["mutmut"]
    assert tool["status_mapping_used"]["no_tests"] == "survived"
    assert "HumanEval_1:" in capsys.readouterr().out


def test_pilot_reports_mutmut_failure(tmp_path):
    cfg = _repo(tmp_path, 1)
    bad = tmp_path / "workspaces" / "humaneval" / "HumanEval_0" / "tests_m0" / "test_reference.py"
    bad.write_text("def test_fail():\n    assert False\n")
    assert pilot.main(["--config", str(cfg), "--n", "1"]) == 1
    report = json.loads((tmp_path / "results" / "m2_pilot.json").read_text())
    assert report["workspaces"][0]["mutmut_status"] == "error"


def test_pilot_needs_enough_workspaces(tmp_path):
    cfg = _repo(tmp_path, 1)
    assert pilot.main(["--config", str(cfg), "--n", "3"]) == 2
