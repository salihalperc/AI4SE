"""Tests for mgtg.mutation.score and mgtg.mutation.tool_info."""

from __future__ import annotations

import pytest

from mgtg.mutation.score import UnmappedStatusError, map_statuses, mutation_score
from mgtg.mutation.tool_info import operator_info, tool_info

MAPPING = {"killed": "killed", "timeout": "killed", "segfault": "killed", "suspicious": "killed",
           "survived": "survived", "no_tests": "survived"}


# ----------------------------------------------------------------------------------------------- score

def test_score_without_equivalents():
    s = mutation_score({"a": "killed", "b": "killed", "c": "survived", "d": "survived"})
    assert (s.killed, s.total, s.equivalent) == (2, 4, 0)
    assert s.value == pytest.approx(2 / 4)


def test_equivalents_are_removed_from_denominator():
    s = mutation_score({"a": "killed", "b": "survived", "c": "survived"}, equivalent={"c"})
    assert s.value == pytest.approx(1 / 2)
    assert s.equivalent == 1


def test_all_equivalent_gives_undefined_score():
    s = mutation_score({"a": "survived"}, equivalent=["a"])
    assert s.value is None


def test_empty_outcomes_give_undefined_score():
    assert mutation_score({}).value is None


def test_killed_mutant_marked_equivalent_is_rejected():
    with pytest.raises(ValueError, match="were killed"):
        mutation_score({"a": "killed", "b": "survived"}, equivalent={"a"})


def test_unknown_equivalent_id_is_rejected():
    with pytest.raises(ValueError, match="not among"):
        mutation_score({"a": "killed"}, equivalent={"zzz"})


def test_raw_status_instead_of_outcome_is_rejected():
    with pytest.raises(ValueError, match="'killed' or 'survived'"):
        mutation_score({"a": "timeout"})


def test_map_statuses_follows_d7():
    raw = {"k": "killed", "t": "timeout", "g": "segfault", "s": "suspicious", "v": "survived", "n": "no_tests"}
    mapped = map_statuses(raw, MAPPING)
    assert mapped == {"k": "killed", "t": "killed", "g": "killed", "s": "killed", "v": "survived", "n": "survived"}


def test_map_statuses_rejects_unknown_status():
    with pytest.raises(UnmappedStatusError, match="not_checked"):
        map_statuses({"a": "not_checked"}, MAPPING)


# ------------------------------------------------------------------------------------------- tool info

FAKE_MUTATORS = '''
def operator_a(node):
    """Swap things.

    More text."""

def operator_b(node):
    pass

_operator_mapping = {cst.Plus: cst.Minus, cst.Eq: cst.NotEq}
mutation_operators: OPERATORS_TYPE = [
    (cst.BaseNumber, operator_a),
    (cst.Call, operator_b),
]
'''


def test_operator_info_parses_list_docs_and_swaps():
    info = operator_info(FAKE_MUTATORS)
    assert info["operators"] == [
        {"node_type": "cst.BaseNumber", "operator": "operator_a", "doc": "Swap things."},
        {"node_type": "cst.Call", "operator": "operator_b", "doc": ""},
    ]
    assert info["operator_swap_table"] == ["cst.Plus -> cst.Minus", "cst.Eq -> cst.NotEq"]


def test_operator_info_without_swap_table():
    src = "def f(n):\n    pass\nmutation_operators = [(cst.Name, f)]\n"
    assert operator_info(src)["operator_swap_table"] == []


def test_operator_info_requires_operator_list():
    with pytest.raises(KeyError):
        operator_info("x = 1\n")


def test_operator_info_rejects_non_list():
    with pytest.raises(ValueError, match="not a list"):
        operator_info("mutation_operators = make()\n")


def test_operator_info_rejects_malformed_entry():
    with pytest.raises(ValueError, match="unexpected operator entry"):
        operator_info("mutation_operators = [(a, b, c)]\n")


def test_tool_info_reads_installed_mutmut():
    info = tool_info()
    assert info["tool"] == "mutmut"
    assert info["version"] == "3.8.1"  # pinned in requirements.txt
    assert len(info["mutators_file_sha256"]) == 64
    assert info["operators"] and all(o["operator"].startswith("operator_") for o in info["operators"])
