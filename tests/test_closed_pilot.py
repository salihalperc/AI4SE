"""Tests for the closed-model pilot report (mgtg.analysis.closed_pilot), on a toy pilot written to tmp_path."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mgtg.analysis import closed_pilot as cp

MUT = [f"solution.x_f__mutmut_{i}" for i in (1, 2, 3)]


def _rec(seq, origin, status, target=None):
    return {"seq": seq, "origin": origin, "status": status, "target_mutant": target}


def _write_pilot(root: Path, name: str, ws: str, prices: list[tuple[int, int, float]] | None = None) -> Path:
    """One task: M2 targets MUT[0] (accepted, killed) and MUT[1] (missed, but killed later); MUT[2] survives."""
    out = root / name
    (out / "cells").mkdir(parents=True)
    tid = ws.replace("_", "/")
    final = {"mutant_status": {MUT[0]: "killed", MUT[1]: "timeout", MUT[2]: "survived"}}
    cells = {
        "M0": {"cut_id": tid, "final": {"mutant_status": {m: "survived" for m in MUT}}},
        "M1": {"cut_id": tid, "model": "m-x", "final": {"mutant_status": {m: "survived" for m in MUT}},
               "log_dir": f"logs/{name}/m1", "test_records": []},
        "M2": {"cut_id": tid, "model": "m-x", "final": final, "log_dir": f"logs/{name}/m2",
               "targeted": {MUT[0]: 1, MUT[1]: 1},
               "test_records": [_rec(1, "initial", "accepted"), _rec(2, "kill", "accepted", MUT[0]),
                                _rec(3, "kill", "accepted_missed_target", MUT[1]), _rec(4, "more", "accepted")]},
    }
    for m, c in cells.items():
        (out / "cells" / f"{ws}__{m}.json").write_text(json.dumps(c))
    if prices is not None:   # paid pilot: logs + ledger
        ledger = []
        calls = {"m1": [], "m2": []}
        for i, (tin, tout, usd) in enumerate(prices):
            sid = f"s{i}"
            ledger += [{"event": "pending", "id": sid}, {"event": "completed", "id": sid, "input_tokens": tin,
                                                         "output_tokens": tout, "cost_usd": usd}]
            calls["m1" if i < 2 else "m2"].append(
                {"cached": False, "provider_meta": {"spend_id": sid}, "stop_reason": "end_turn",
                 "purpose": "initial_suite", "kind": "initial", "output_tokens": tout, "context": {"call_seq": i + 1}})
        # M2's initial call is a free cache replay of M1's
        calls["m2"].insert(0, {**calls["m1"][0], "cached": True})
        calls["m2"].append({"cached": False, "provider_meta": {"spend_id": "s9"}, "stop_reason": "refusal",
                            "purpose": "kill_mutant", "kind": "initial", "output_tokens": 7,
                            "warnings": ["refusal: x"], "context": {"call_seq": 9}})
        ledger += [{"event": "pending", "id": "s9"},
                   {"event": "completed", "id": "s9", "input_tokens": 5, "output_tokens": 7, "cost_usd": 0.5}]
        for k, cs in calls.items():
            d = root / "logs" / name / k
            d.mkdir(parents=True)
            (d / "llm_calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cs))
        (out / "spend.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ledger))
        (out / "selection.json").write_text(json.dumps({"candidates": [ws, "HumanEval_7", "HumanEval_8"]}))
    return out


def test_kill_rate_counts_accepted_and_final_run_kills(tmp_path):
    out = _write_pilot(tmp_path, "p", "HumanEval_5")
    k = cp.kill_rate(out)
    assert k["total"] == {"targeted": 2, "accepted": 1, "missed_target": 1, "killed_in_final_run": 2}
    assert k["models"] == ["m-x"]


def test_mutant_history_lists_every_method_and_pilot(tmp_path):
    a = _write_pilot(tmp_path, "a", "HumanEval_5")
    b = _write_pilot(tmp_path, "b", "HumanEval_5")
    rows = cp.mutant_history([a, b, tmp_path / "missing"], "HumanEval_5", MUT[0])
    assert [(r["method"], r["status"], r["targeted"]) for r in rows[:3]] == [
        ("M0", "survived", False), ("M1", "survived", False), ("M2", "killed", True)]
    assert len(rows) == 6


def test_cell_costs_join_ledger_skip_cache_replays_and_list_refusals(tmp_path):
    out = _write_pilot(tmp_path, "p", "HumanEval_5", prices=[(100, 10, 0.25), (200, 20, 0.5), (300, 30, 1.0)])
    c = cp.cell_costs(tmp_path, out)
    by = {x["method"]: x for x in c["cells"]}
    assert by["M1"]["usd"] == pytest.approx(0.75) and by["M1"]["paid"] == 2 and by["M1"]["cached"] == 0
    assert by["M2"]["usd"] == pytest.approx(1.5) and by["M2"]["cached"] == 1 and by["M2"]["input_tokens"] == 305
    assert c["ledger_unmatched"] == 0 and c["ledger_usd"] == pytest.approx(2.25)
    assert [(r["method"], r["call_seq"]) for r in c["refusals"]] == [("M2", 9)]


def test_cell_costs_refuse_a_live_call_without_ledger_entry(tmp_path):
    out = _write_pilot(tmp_path, "p", "HumanEval_5", prices=[(1, 1, 0.1), (1, 1, 0.1), (1, 1, 0.1)])
    (out / "spend.jsonl").write_text(json.dumps({"event": "pending", "id": "s0"}) + "\n")
    with pytest.raises(ValueError, match="without a completed ledger entry"):
        cp.cell_costs(tmp_path, out)


def test_projection_unadjusted_and_mutant_scaled():
    costs = {"cells": [{"workspace": "HumanEval_1", "usd": 1.0}, {"workspace": "HumanEval_1", "usd": 1.0},
                       {"workspace": "HumanEval_2", "usd": 4.0}]}
    census = {"cuts": [{"workspace": "HumanEval_1", "n_mutants": 10}, {"workspace": "HumanEval_2", "n_mutants": 30},
                       {"workspace": "HumanEval_3", "n_mutants": 5}, {"workspace": "HumanEval_4", "n_mutants": 15}]}
    p = cp.projection(costs, census, candidates=["HumanEval_1", "HumanEval_3", "HumanEval_4"], dev=["HumanEval_1"],
                      n_seeds=3)
    assert p["mean_usd_per_task_seed"] == pytest.approx(3.0)           # (2 + 4) / 2
    assert p["usd_per_census_mutant"] == pytest.approx(6.0 / 40)
    sub = p["targets"]["subset_minus_dev"]
    assert sub["n_tasks"] == 2 and sub["usd_unadjusted"] == pytest.approx(3.0 * 2 * 3)
    assert sub["usd_mutant_scaled"] == pytest.approx(6.0 / 40 * 10 * 2 * 3)
    assert p["targets"]["all"]["n_tasks"] == 4


def test_main_writes_report(tmp_path, capsys):
    out = _write_pilot(tmp_path, "paid", "HumanEval_5", prices=[(1, 1, 0.1), (1, 1, 0.1), (1, 1, 0.1)])
    other = _write_pilot(tmp_path, "open", "HumanEval_5")
    census = tmp_path / "census.json"
    census.write_text(json.dumps({"cuts": [{"workspace": w, "n_mutants": n} for w, n in
                                           (("HumanEval_5", 3), ("HumanEval_7", 9), ("HumanEval_8", 12))]}))
    assert cp.main(["--base", str(tmp_path), "--out", "paid", "--compare", "open", "--census", str(census),
                    "--mutant", "HumanEval_5", MUT[0], "--dev", "HumanEval_5"]) == 0
    text = (out / "closed_pilot.md").read_text()
    rep = json.loads((out / "closed_pilot.json").read_text())
    assert [k["pilot"] for k in rep["kill_rates"]] == ["paid", "open"]
    assert rep["projection"]["targets"]["subset_minus_dev"]["n_tasks"] == 2
    assert "Calls with stop reason `refusal`: 1" in text and "| HumanEval/5 | M2 |" in text
    assert "HumanEval_5 · " + MUT[0] in text and other.exists()
