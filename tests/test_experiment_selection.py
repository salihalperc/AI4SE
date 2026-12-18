"""Tests for the D34 subject selection (mgtg.experiment.selection)."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from mgtg.experiment import selection as sel

ROOT = Path(__file__).resolve().parents[1]


def _census(rows):
    return {"cuts": [{"workspace": f"HumanEval_{i}", "mutmut_status": st, "ms_m0": ms, "n_mutants": n}
                     for i, (st, ms, n) in rows.items()]}


CENSUS = _census({0: ("ok", 0.9, 12), 1: ("ok", 1.0, 30), 2: ("ok", 0.5, 9), 3: ("ok", 0.8, 10),
                  4: ("error", None, 0), 5: ("ok", 0.95, 40), 10: ("ok", 0.7, 11), 11: ("ok", 0.2, 20)})


def test_build_selection_applies_rule_dev_exclusion_and_seeded_sample():
    s = sel.build_selection(CENSUS, "abc", min_mutants=10, dev_set=["HumanEval_5"], n_open=2, open_seed=7)
    # MS < 1, >= 10 mutants, natural order (10 after 3, not after 1), dev set removed
    assert s["sets"]["S65"] == ["HumanEval_0", "HumanEval_3", "HumanEval_10", "HumanEval_11"]
    assert s["n_candidates"] == 5 and s["census_sha256"] == "abc"
    assert s["sets"]["S20"] == random.Random(7).sample(s["sets"]["S65"], 2)
    assert sel.subject_set(s, "S20") == s["sets"]["S20"]
    with pytest.raises(ValueError, match="unknown subject set"):
        sel.subject_set(s, "S3")


def test_build_selection_refuses_bad_inputs():
    with pytest.raises(ValueError, match="dev-set"):
        sel.build_selection(CENSUS, "x", 10, ["HumanEval_1"], 1, 1)      # MS(M0) = 1: not a candidate
    with pytest.raises(ValueError, match="fewer than"):
        sel.build_selection(CENSUS, "x", 10, [], 9, 1)


def test_committed_selection_matches_the_config_and_census():
    """The pre-registered file is exactly what the D34 rule gives on the committed census."""
    from mgtg.config import load_config
    import hashlib
    cfg = load_config(ROOT / "config.yaml")
    raw = (ROOT / cfg.paths.results / "m2_census.json").read_bytes()
    e = cfg.experiment
    fresh = sel.build_selection(json.loads(raw), hashlib.sha256(raw).hexdigest(), cfg.analysis.min_mutants_N,
                                e.dev_set, e.open_subset_size, e.open_subset_seed)
    committed = sel.load_selection(ROOT / e.selection_path)
    assert committed == fresh
    s65, s20 = committed["sets"]["S65"], committed["sets"]["S20"]
    assert not set(e.dev_set) & set(s65) and set(s20) <= set(s65) and len(set(s20)) == e.open_subset_size


def test_main_writes_once_and_refuses_to_change(tmp_path, capsys):
    cfg_text = (ROOT / "config.yaml").read_text()
    (tmp_path / "config.yaml").write_text(cfg_text)
    (tmp_path / "results").mkdir()
    census = _census({i: ("ok", 0.5, 10 + i) for i in list(range(30)) + [32, 64, 96]})
    (tmp_path / "results" / "m2_census.json").write_text(json.dumps(census))
    assert sel.main(["--config", str(tmp_path / "config.yaml")]) == 0
    out = tmp_path / "results" / "experiment" / "selection.json"
    first = out.read_text()
    assert sel.main(["--config", str(tmp_path / "config.yaml")]) == 0 and out.read_text() == first
    census["cuts"].append({"workspace": "HumanEval_40", "mutmut_status": "ok", "ms_m0": 0.5, "n_mutants": 12})
    (tmp_path / "results" / "m2_census.json").write_text(json.dumps(census))
    assert sel.main(["--config", str(tmp_path / "config.yaml")]) == 1 and out.read_text() == first
    assert "pre-registered" in capsys.readouterr().out
