"""Tests for the D25 output-token report (mgtg.analysis.output_tokens)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mgtg.analysis import output_tokens as ot


def test_nearest_rank_returns_observed_values():
    vals = list(range(1, 101))
    assert ot.nearest_rank(vals, 50) == 50 and ot.nearest_rank(vals, 95) == 95 and ot.nearest_rank(vals, 100) == 100
    assert ot.nearest_rank([7], 95) == 7 and ot.nearest_rank([3, 1, 2], 0) == 1
    with pytest.raises(ValueError):
        ot.nearest_rank([], 50)


def test_proposed_cap_is_twice_p95_rounded_up():
    assert ot.proposed_cap(268) == 576 and ot.proposed_cap(95) == 192 and ot.proposed_cap(64) == 128


def test_group_and_success_rules():
    assert ot.group_of({"purpose": "repair_kill", "kind": "initial"}) == "repair"
    assert ot.group_of({"purpose": "kill_mutant", "kind": "format_repair"}) == "format repair"
    assert ot.group_of({"purpose": "more_suite", "kind": "initial"}) == "m1 more"
    assert ot.is_success({"parsed": {}, "stop_reason": "stop"})
    assert not ot.is_success({"parsed": {}, "stop_reason": "length"})
    assert not ot.is_success({"parsed": None, "stop_reason": "stop"})


def _call(purpose, out, parsed=True, stop="stop", cached=False, kind="initial", seq=1):
    return {"purpose": purpose, "kind": kind, "output_tokens": out, "parsed": {} if parsed else None,
            "stop_reason": stop, "cached": cached, "latency_s": out / 10,
            "provider_meta": {"eval_duration": int(out / 10 * 1e9)}, "context": {"call_seq": seq}}


def test_report_from_manifest_counts_live_calls_only(tmp_path, capsys):
    out = tmp_path / "results" / "pilot"
    out.mkdir(parents=True)
    (out / "manifest.json").write_text(json.dumps({"runs": [{"run_id": "r1"}, {"run_id": "r2"}]}))
    calls = {"r1/T__M2": [_call("kill_mutant", v, seq=i) for i, v in enumerate([100, 200, 300], 1)]
                         + [_call("kill_mutant", 2048, parsed=False, stop="length", seq=4),
                            _call("kill_mutant", 2048, parsed=False, stop="length", kind="format_repair", seq=4)],
             "r2/T__M1": [_call("repair_more", 50), _call("repair_more", 60),
                          _call("initial_suite", 400), _call("initial_suite", 400, cached=True)]}
    for rel, cs in calls.items():
        d = tmp_path / "results" / "runs" / rel
        d.mkdir(parents=True)
        (d / "llm_calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cs))
    assert ot.main(["--out", str(out), "--base", str(tmp_path)]) == 0
    s = json.loads((out / "output_tokens.json").read_text())
    kill = s["groups"]["m2 kill"]
    assert kill["calls"] == 4 and kill["successful"] == 3 and kill["truncated"] == 1
    assert (kill["median"], kill["p95"], kill["max"]) == (200, 300, 300) and kill["proposed_cap"] == 640
    assert s["groups"]["m1 suite"]["calls"] == 1 and "proposed_cap" not in s["groups"]["m1 suite"]
    assert s["groups"]["repair"]["proposed_cap"] == 128
    hits = s["cap_hits"]
    assert len(hits) == 2 and all(h["group"] == "m2 kill" for h in hits)
    assert hits[0]["est_seconds_saved"] == pytest.approx((2048 - 640) / 10)
    md = (out / "output_tokens.md").read_text()
    assert "| m2 kill | 2048 | 4 | 3 | 1 | 200 |" in md and "the first answers alone account for 141 s over 1 hits" in md
    assert "Small samples" in md and "D25" in capsys.readouterr().out


def test_cap_in_effect_is_read_from_the_call_logs():
    calls = [{**_call("kill_mutant", 100), "num_predict": 1024}, {**_call("repair_kill", 50), "max_tokens": 512},
             _call("initial_suite", 400)]
    s = ot.summarise(calls, 2048)
    assert s["groups"]["m2 kill"]["logged_caps"] == [1024] and s["groups"]["repair"]["logged_caps"] == [512]
    md = ot.render(s, "results/x")
    assert "| m2 kill | 1024 |" in md and "| repair | 512 |" in md and "| m1 suite | 2048 |" in md
