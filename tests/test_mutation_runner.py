"""Tests for mgtg.mutation.runner. These run real mutmut 3.8.1 on a tiny CUT (about 1 s per run)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mgtg.mutation.runner import (
    MutmutRun,
    Mutant,
    mutmut_pyproject,
    normalize_status,
    run_mutmut,
    run_tests_on_mutant,
)

MAPPING = {"killed": "killed", "timeout": "killed", "segfault": "killed", "suspicious": "killed",
           "survived": "survived", "no_tests": "survived"}

# `a > 0` -> `a >= 0` is equivalent here (a == 0 returns b either way); `a > 0` -> `a > 1` is killable.
SOLUTION = "def add_if_pos(a, b):\n    if a > 0:\n        return a + b\n    return b\n"
WEAK_TEST = "from solution import add_if_pos\n\ndef test_basic():\n    assert add_if_pos(2, 3) == 5\n"
KILL_A_GT_1 = "from solution import add_if_pos\n\ndef test_one():\n    assert add_if_pos(1, 3) == 4\n"


def _workspace(tmp_path: Path, tests: dict[str, str]) -> Path:
    ws = tmp_path / "ws"
    (ws / "tests_m0").mkdir(parents=True)
    (ws / "solution.py").write_text(SOLUTION)
    for name, code in tests.items():
        (ws / "tests_m0" / name).write_text(code)
    return ws


@pytest.fixture
def weak_run(tmp_path) -> tuple[Path, MutmutRun]:
    ws = _workspace(tmp_path, {"test_a.py": WEAK_TEST})
    return ws, run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=MAPPING)


def _survivor_with(run: MutmutRun, needle: str) -> Mutant:
    return next(m for m in run.survivors() if needle in m.diff)


def test_run_reports_statuses_outcomes_and_diffs(weak_run):
    _, run = weak_run
    assert run.status == "ok"
    assert run.mutmut_version == "3.8.1"
    assert run.mutants, "mutmut produced no mutants"
    assert all(m.name.startswith("solution.x_add_if_pos__mutmut_") for m in run.mutants)
    assert {m.outcome for m in run.mutants} <= {"killed", "survived"}
    assert all(m.diff.startswith("--- solution.py") for m in run.mutants)
    # the weak test cannot see a > 1 or a >= 0
    assert "+    if a > 1:" in _survivor_with(run, "a > 1").diff
    assert _survivor_with(run, "a >= 0")
    assert run.status_counts() == {s: sum(m.status == s for m in run.mutants) for s in run.status_counts()}
    assert "survived" in run.status_counts()


def test_original_workspace_untouched(weak_run):
    ws, _ = weak_run
    assert sorted(p.name for p in ws.iterdir()) == ["solution.py", "tests_m0"]


def test_single_mutant_check_agrees_with_mutmut(weak_run):
    ws, run = weak_run
    (ws / "tests_m0" / "test_new.py").write_text(KILL_A_GT_1)
    target = _survivor_with(run, "a > 1")
    on_mutant = run_tests_on_mutant(ws, ["tests_m0/test_new.py"], run.mutated_source, target.name, 60)
    on_original = run_tests_on_mutant(ws, ["tests_m0/test_new.py"], run.mutated_source, "", 60)
    assert on_mutant.status == "failed"
    assert on_original.status == "passed"


def test_single_mutant_check_on_equivalent_mutant_passes(weak_run):
    ws, run = weak_run
    (ws / "tests_m0" / "test_new.py").write_text(KILL_A_GT_1)
    eq = _survivor_with(run, "a >= 0")
    assert run_tests_on_mutant(ws, ["tests_m0/test_new.py"], run.mutated_source, eq.name, 60).status == "passed"


def test_fresh_dir_per_evaluation_sees_new_tests(weak_run):
    """D14: mutmut caches by function hash; our runner must not, so a new killing test counts."""
    ws, before = weak_run
    target = _survivor_with(before, "a > 1").name
    (ws / "tests_m0" / "test_new.py").write_text(KILL_A_GT_1)
    after = run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=MAPPING)
    assert after.by_name()[target].outcome == "killed"
    assert len(after.survivors()) < len(before.survivors())


def test_mutant_ids_and_diffs_are_stable_across_runs(weak_run):
    ws, first = weak_run
    second = run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=MAPPING)
    assert [(m.name, m.diff) for m in first.mutants] == [(m.name, m.diff) for m in second.mutants]


def test_selected_test_file_only(tmp_path):
    """Only the listed test paths are used: an extra killing file in the dir is ignored."""
    ws = _workspace(tmp_path, {"test_a.py": WEAK_TEST, "test_b.py": KILL_A_GT_1})
    only_a = run_mutmut(ws, ["tests_m0/test_a.py"], timeout_s=120, status_mapping=MAPPING)
    both = run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=MAPPING)
    assert len(both.survivors()) < len(only_a.survivors())


def test_failing_suite_on_original_is_an_error(tmp_path):
    ws = _workspace(tmp_path, {"test_a.py": "from solution import add_if_pos\n\ndef test_x():\n    assert add_if_pos(2, 3) == 6\n"})
    run = run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=MAPPING)
    assert run.status == "error"
    assert run.mutants == [] and run.output_tail


def test_timeout_kills_mutmut(tmp_path):
    ws = _workspace(tmp_path, {"test_a.py": "import time\n\ndef test_slow():\n    time.sleep(60)\n"})
    run = run_mutmut(ws, ["tests_m0"], timeout_s=3, status_mapping=MAPPING)
    assert run.status == "timeout"
    assert run.wall_clock_s < 30


def test_unmapped_status_gives_none_outcome(tmp_path):
    ws = _workspace(tmp_path, {"test_a.py": WEAK_TEST})
    run = run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping={"killed": "killed"})
    assert any(m.status == "survived" and m.outcome is None for m in run.mutants)


def test_missing_test_path_raises(tmp_path):
    ws = _workspace(tmp_path, {"test_a.py": WEAK_TEST})
    with pytest.raises(FileNotFoundError):
        run_mutmut(ws, ["tests_m0/nope.py"], timeout_s=60, status_mapping=MAPPING)


def test_max_children_is_accepted(tmp_path):
    ws = _workspace(tmp_path, {"test_a.py": WEAK_TEST})
    assert run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=MAPPING, max_children=1).status == "ok"


def test_pyproject_lists_tests_in_also_copy_and_selection():
    text = mutmut_pyproject(["tests_m0", "tests_gen/test_x.py"])
    assert 'source_paths = ["solution.py"]' in text
    assert 'also_copy = ["tests_m0", "tests_gen"]' in text
    assert 'pytest_add_cli_args_test_selection = ["tests_m0", "tests_gen/test_x.py"]' in text
    assert "tests_dir" not in text  # deprecated in 3.8.1


@pytest.mark.parametrize(("raw", "norm"), [("no tests", "no_tests"), ("killed", "killed"), (" timeout ", "timeout")])
def test_normalize_status(raw, norm):
    assert normalize_status(raw) == norm


def test_source_without_mutants_is_no_mutants_not_error(tmp_path):
    ws = tmp_path / "ws"
    (ws / "tests_m0").mkdir(parents=True)
    (ws / "solution.py").write_text("def strlen(s):\n    return len(s)\n")  # mutmut 3.8.1: 0 mutants
    (ws / "tests_m0" / "test_a.py").write_text("from solution import strlen\n\ndef test_x():\n    assert strlen('ab') == 2\n")
    run = run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=MAPPING)
    assert run.status == "no_mutants"
    assert run.mutants == [] and "no mutants" in run.note


def test_tests_reaching_no_mutant_give_no_tests_status(tmp_path):
    ws = _workspace(tmp_path, {"test_a.py": "def test_unrelated():\n    assert True\n"})
    run = run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=MAPPING)
    assert run.status == "ok"
    assert run.mutants and all(m.status == "no_tests" and m.outcome == "survived" for m in run.mutants)
    assert "no_tests" in run.note


def test_partially_reached_mutants_use_mutmut_no_tests_status(tmp_path):
    ws = tmp_path / "ws"
    (ws / "tests_m0").mkdir(parents=True)
    (ws / "solution.py").write_text("def f(a):\n    return a + 1\n\ndef g():\n    return 2\n")
    (ws / "tests_m0" / "test_a.py").write_text("from solution import g\n\ndef test_g():\n    assert g() == 2\n")
    run = run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=MAPPING)
    assert run.status == "ok" and run.note == ""
    assert {m.status for m in run.mutants if "x_f__" in m.name} == {"no_tests"}
    assert {m.status for m in run.mutants if "x_g__" in m.name} == {"killed"}
