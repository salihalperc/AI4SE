"""Unit tests for mgtg.subjects.humaneval (converter, loader, workspace builder, verifier)."""

from __future__ import annotations

import ast
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from mgtg.subjects import humaneval as he

SOL_SIMPLE = 'def add(a, b):\n    """Add."""\n    return a + b\n'
TEST_SPLIT = (
    "METADATA = {'author': 'x'}\n\n"
    "def check(candidate):\n"
    "    '''docstring is ignored'''\n"
    "    assert candidate(1, 2) == 3\n"
    "    assert candidate(-1, 1) == 0, 'msg kept'\n"
)
TEST_WRAPPED = (
    "def check(candidate):\n"
    "    import math\n"
    "    for i in range(3):\n"
    "        assert candidate(i, 0) == i\n"
)
SOL_HELPER = (
    "def helper(x):\n    return x * 2\n\n"
    "def inverse(y):\n    return y // 2\n"
)
TEST_HELPER = "def check(candidate):\n    for i in range(5):\n        assert candidate(helper(i)) == i\n"


def _problem(task_id="HumanEval/0", sol=SOL_SIMPLE, test=TEST_SPLIT, entry="add") -> he.Problem:
    # prompt + canonical_solution == sol; split at the docstring end to mimic the dataset
    cut = sol.index('"""Add."""') + len('"""Add."""\n') if '"""Add."""' in sol else 0
    return he.Problem(task_id=task_id, prompt=sol[:cut], canonical_solution=sol[cut:], test=test, entry_point=entry)


def _functions(code: str) -> list[str]:
    return [n.name for n in ast.parse(code).body if isinstance(n, ast.FunctionDef)]


# ------------------------------------------------------------------------------------------- converter

def test_all_assert_check_is_split_one_test_per_assert():
    conv = he.convert_check_to_pytest(TEST_SPLIT, "add", SOL_SIMPLE)
    assert conv.mode == "split"
    assert _functions(conv.code) == ["test_case_001", "test_case_002"]
    assert conv.n_tests == 2


def test_split_tests_bind_candidate_and_keep_assert_message():
    conv = he.convert_check_to_pytest(TEST_SPLIT, "add", SOL_SIMPLE)
    assert "candidate = add" in conv.code
    assert "'msg kept'" in conv.code
    assert "docstring is ignored" not in conv.code


def test_module_level_preamble_is_preserved():
    conv = he.convert_check_to_pytest(TEST_SPLIT, "add", SOL_SIMPLE)
    assert "METADATA" in conv.code


def test_check_with_loops_is_wrapped_into_single_test():
    conv = he.convert_check_to_pytest(TEST_WRAPPED, "add", SOL_SIMPLE)
    assert conv.mode == "wrapped"
    assert _functions(conv.code) == ["check", "test_check"]
    assert "check(add)" in conv.code


def test_helpers_defined_in_solution_are_imported():
    conv = he.convert_check_to_pytest(TEST_HELPER, "inverse", SOL_HELPER)
    assert conv.imported_names == ("inverse", "helper")
    assert "from solution import inverse, helper" in conv.code


def test_builtins_and_test_local_names_are_not_imported():
    sol = "def f(x):\n    return len(x)\n\ndef METADATA():\n    pass\n"
    test = "METADATA = {}\n\ndef check(candidate):\n    assert candidate([1]) == len([1])\n"
    conv = he.convert_check_to_pytest(test, "f", sol)
    assert conv.imported_names == ("f",)


def test_missing_check_raises():
    with pytest.raises(ValueError, match="check"):
        he.convert_check_to_pytest("def other(c):\n    pass\n", "add", SOL_SIMPLE)


def test_check_with_wrong_arity_raises():
    with pytest.raises(ValueError, match="exactly one"):
        he.convert_check_to_pytest("def check(a, b):\n    assert a\n", "add", SOL_SIMPLE)


def test_entry_point_missing_from_solution_raises():
    with pytest.raises(ValueError, match="entry point"):
        he.convert_check_to_pytest(TEST_SPLIT, "nope", SOL_SIMPLE)


def test_check_with_only_docstring_is_wrapped():
    conv = he.convert_check_to_pytest("def check(candidate):\n    '''nothing'''\n", "add", SOL_SIMPLE)
    assert conv.mode == "wrapped"


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("def check(c):\n    import random\n    assert c(random.random())\n", True),
        ("def check(c):\n    from random import randint\n    assert c(randint(1, 2))\n", True),
        ("def check(c):\n    import random\n    rng = random.Random(42)\n    assert c(rng.random())\n", False),
        ("def check(c):\n    import random\n    rng = random.Random()\n    assert c(rng.random())\n", True),
        ("def check(c):\n    assert c(1)\n", False),
    ],
)
def test_nondeterministic_check_detection(src, expected):
    assert he.check_is_nondeterministic(src) is expected


# --------------------------------------------------------------------------------------------- dataset

def _write_jsonl_gz(path: Path, problems: list[he.Problem]) -> str:
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for p in problems:
            fh.write(p.model_dump_json() + "\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_load_problems_roundtrip(tmp_path):
    path = tmp_path / "he.jsonl.gz"
    _write_jsonl_gz(path, [_problem(), _problem(task_id="HumanEval/1")])
    loaded = he.load_problems(path)
    assert [p.task_id for p in loaded] == ["HumanEval/0", "HumanEval/1"]


def test_load_problems_plain_jsonl(tmp_path):
    path = tmp_path / "he.jsonl"
    path.write_text(_problem().model_dump_json() + "\n\n", encoding="utf-8")
    assert len(he.load_problems(path)) == 1


def test_ensure_dataset_accepts_matching_checksum(tmp_path):
    path = tmp_path / "he.jsonl.gz"
    sha = _write_jsonl_gz(path, [_problem()])
    assert he.ensure_dataset(path, "http://unused.invalid", sha) == path


def test_ensure_dataset_rejects_wrong_checksum(tmp_path):
    path = tmp_path / "he.jsonl.gz"
    _write_jsonl_gz(path, [_problem()])
    with pytest.raises(he.DatasetChecksumError):
        he.ensure_dataset(path, "http://unused.invalid", "0" * 64)


def test_ensure_dataset_downloads_when_missing(tmp_path):
    src = tmp_path / "src.jsonl.gz"
    sha = _write_jsonl_gz(src, [_problem()])
    dest = tmp_path / "sub" / "he.jsonl.gz"
    he.ensure_dataset(dest, src.as_uri(), sha)
    assert dest.read_bytes() == src.read_bytes()


def test_workspace_dirname_replaces_slash():
    assert he.workspace_dirname("HumanEval/12") == "HumanEval_12"


# ------------------------------------------------------------------------------------ build and verify

def test_build_workspace_writes_layout_and_meta(tmp_path):
    ws, conv = he.build_workspace(_problem(), tmp_path, "ab" * 32)
    assert ws.solution_path.read_text() == SOL_SIMPLE
    assert (ws.m0_tests_dir / he.M0_TEST_FILE).read_text() == conv.code
    meta = json.loads((ws.root / "meta.json").read_text())
    assert meta["task_id"] == "HumanEval/0"
    assert meta["conversion_mode"] == "split"
    assert meta["n_m0_tests"] == 2


def test_build_workspace_replaces_stale_files(tmp_path):
    ws, _ = he.build_workspace(_problem(), tmp_path, "ab" * 32)
    (ws.root / "stale.txt").write_text("old")
    ws2, _ = he.build_workspace(_problem(), tmp_path, "ab" * 32)
    assert not (ws2.root / "stale.txt").exists()


def test_verify_passes_for_correct_solution(tmp_path):
    ws, conv = he.build_workspace(_problem(), tmp_path, "ab" * 32)
    res = he.verify_workspace(ws, conv, nondeterministic=False, timeout_s=60)
    assert res.status == "passed"
    assert res.n_passed == 2 and res.failures == []


def test_verify_reports_failures_for_wrong_solution(tmp_path):
    wrong = SOL_SIMPLE.replace("a + b", "a - b")
    ws, conv = he.build_workspace(_problem(sol=wrong), tmp_path, "ab" * 32)
    res = he.verify_workspace(ws, conv, nondeterministic=False, timeout_s=60)
    assert res.status == "failed"
    assert res.n_failed == 2
    assert all("test_case_" in f["nodeid"] for f in res.failures)
    assert res.output_tail  # kept for diagnosis


def test_verify_wrapped_helper_workspace(tmp_path):
    p = he.Problem(task_id="HumanEval/9", prompt="", canonical_solution=SOL_HELPER, test=TEST_HELPER, entry_point="inverse")
    ws, conv = he.build_workspace(p, tmp_path, "ab" * 32)
    res = he.verify_workspace(ws, conv, nondeterministic=False, timeout_s=60)
    assert conv.mode == "wrapped" and res.status == "passed"


def _mini_repo(tmp_path: Path, problems: list[he.Problem]) -> Path:
    data = tmp_path / "data" / "he.jsonl.gz"
    data.parent.mkdir(parents=True)
    sha = _write_jsonl_gz(data, problems)
    repo_cfg = Path(__file__).resolve().parents[1] / "config.yaml"
    import yaml

    cfg = yaml.safe_load(repo_cfg.read_text())
    cfg["subjects"]["humaneval"] = {
        "url": "http://unused.invalid", "path": "data/he.jsonl.gz", "sha256": sha, "m0_random_seed": 0,
    }
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    return cfg_path


def test_main_writes_report_and_exit_code(tmp_path, capsys):
    wrong = SOL_SIMPLE.replace("a + b", "a * b")
    cfg = _mini_repo(tmp_path, [_problem(), _problem(task_id="HumanEval/1", sol=wrong)])
    rc = he.main(["--config", str(cfg), "--workers", "2"])
    report = json.loads((tmp_path / "results" / "m1_workspaces.json").read_text())
    assert rc == 1
    assert report["summary"]["n_workspaces"] == 2
    assert report["summary"]["n_passed"] == 1
    assert [x["task_id"] for x in report["not_passed"]] == ["HumanEval/1"]
    assert "NOT PASSED HumanEval/1" in capsys.readouterr().out


def test_main_limit_and_success_exit_code(tmp_path):
    cfg = _mini_repo(tmp_path, [_problem(), _problem(task_id="HumanEval/1")])
    out = tmp_path / "r.json"
    rc = he.main(["--config", str(cfg), "--limit", "1", "--out", str(out)])
    report = json.loads(out.read_text())
    assert rc == 0
    assert report["summary"]["n_workspaces"] == 1
    assert report["dataset"]["n_problems_in_file"] == 2


# ------------------------------------------------------------------------- determinism of M0 (D15)

# The solution always fails and puts its argument into the error message, so the junit failure messages
# reveal exactly which random inputs the converted test drew.
SOL_ECHO = "def echo(x):\n    raise ValueError(f'input={x}')\n"
TEST_RANDOM_WRAPPED = (
    "def check(candidate):\n"
    "    from random import randint\n"
    "    for _ in range(3):\n"
    "        assert candidate(randint(0, 10**12)) == 0\n"
)
TEST_RANDOM_SPLIT = "def check(candidate):\n    assert candidate(__import__('random').random()) == 0\n"


def _drawn_inputs(tmp_path: Path, test_src: str, seed: int | None, run_id: int) -> list[str]:
    from mgtg.validate.sandbox import run_pytest

    root = tmp_path / f"ws{run_id}"
    (root / "tests_m0").mkdir(parents=True)
    (root / "solution.py").write_text(SOL_ECHO)
    conv = he.convert_check_to_pytest(test_src, "echo", SOL_ECHO, random_seed=seed)
    (root / "tests_m0" / "test_reference.py").write_text(conv.code)
    run = run_pytest(root, ["tests_m0"], timeout_s=60)
    assert run.status == "failed"
    return [t.message for t in run.tests]


@pytest.mark.parametrize("test_src", [TEST_RANDOM_WRAPPED, TEST_RANDOM_SPLIT])
def test_seeded_conversion_draws_identical_inputs_across_runs(tmp_path, test_src):
    first = _drawn_inputs(tmp_path, test_src, seed=0, run_id=1)
    second = _drawn_inputs(tmp_path, test_src, seed=0, run_id=2)
    assert first == second
    assert all("input=" in m for m in first)


def test_unseeded_conversion_draws_different_inputs(tmp_path):
    # Control for the test above: without the seed the inputs differ between runs
    # (two equal draws from 0..10**12 are practically impossible).
    first = _drawn_inputs(tmp_path, TEST_RANDOM_WRAPPED, seed=None, run_id=1)
    second = _drawn_inputs(tmp_path, TEST_RANDOM_WRAPPED, seed=None, run_id=2)
    assert first != second


def test_seed_is_first_statement_of_every_test():
    conv = he.convert_check_to_pytest(TEST_SPLIT, "add", SOL_SIMPLE, random_seed=7)
    mod = ast.parse(conv.code)
    tests = [n for n in mod.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    assert tests
    assert all(ast.unparse(t.body[0]) == "random.seed(7)" for t in tests)
    assert any(isinstance(n, ast.Import) and n.names[0].name == "random" for n in mod.body)


def test_no_seed_means_no_random_import():
    conv = he.convert_check_to_pytest(TEST_SPLIT, "add", SOL_SIMPLE)
    assert "random" not in conv.code


def test_build_workspace_seeds_only_nondeterministic_checks(tmp_path):
    det = _problem(task_id="HumanEval/0")
    nondet = he.Problem(task_id="HumanEval/1", prompt="", canonical_solution=SOL_ECHO,
                        test=TEST_RANDOM_WRAPPED, entry_point="echo")
    ws_det, conv_det = he.build_workspace(det, tmp_path, "ab" * 32, m0_random_seed=3)
    ws_nd, conv_nd = he.build_workspace(nondet, tmp_path, "ab" * 32, m0_random_seed=3)
    assert "random.seed" not in conv_det.code
    assert "random.seed(3)" in conv_nd.code
    assert json.loads((ws_det.root / "meta.json").read_text())["m0_random_seed"] is None
    assert json.loads((ws_nd.root / "meta.json").read_text())["m0_random_seed"] == 3


def test_every_unseeded_humaneval_check_gets_seeded(tmp_path):
    """On the real dataset: each problem detected as nondeterministic is converted with a seed."""
    data = Path(__file__).resolve().parents[1] / "data" / "humaneval" / "HumanEval.jsonl.gz"
    problems = [p for p in he.load_problems(data) if he.check_is_nondeterministic(p.test)]
    assert problems  # the dataset does contain such checks
    for p in problems:
        _, conv = he.build_workspace(p, tmp_path, "ab" * 32, m0_random_seed=0)
        tests = [n for n in ast.parse(conv.code).body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
        assert all(ast.unparse(t.body[0]) == "random.seed(0)" for t in tests), p.task_id
