"""Tests for validate/checks.py and the sandbox resource limits (real subprocesses, real mutmut)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mgtg.config import load_config
from mgtg.mutation.runner import run_mutmut
from mgtg.validate import checks
from mgtg.validate.ast_filter import FilterPolicy
from mgtg.validate.sandbox import PytestRun, TestOutcome, run_pytest

CFG = load_config(Path(__file__).resolve().parents[1] / "config.yaml")
POLICY = FilterPolicy.from_config(CFG.validation)
SOLUTION = "def add_if_pos(a, b):\n    if a > 0:\n        return a + b\n    return b\n"
GOOD = "from solution import add_if_pos\n\ndef test_one():\n    assert add_if_pos(1, 3) == 4\n"
WRONG = "from solution import add_if_pos\n\ndef test_one():\n    assert add_if_pos(1, 3) == 5\n"


@pytest.fixture
def ws(tmp_path) -> Path:
    w = tmp_path / "ws"
    (w / "tests_m0").mkdir(parents=True)
    (w / "solution.py").write_text(SOLUTION)
    (w / "tests_m0" / "test_ref.py").write_text(
        "from solution import add_if_pos\n\ndef test_ref():\n    assert add_if_pos(2, 3) == 5\n")
    return w


@pytest.fixture
def mutmut_run(ws):
    run = run_mutmut(ws, ["tests_m0"], timeout_s=120, status_mapping=CFG.mutation.status_mapping)
    assert run.status == "ok"
    return run


def _survivor(run, needle):
    return next(m for m in run.survivors() if needle in m.diff)


# ------------------------------------------------------------------------------------------- static

def test_static_check_requires_the_named_function():
    res = checks.static_check(GOOD, "test_other", POLICY)
    assert not res.ok and "[structure]" in res.reason
    assert checks.static_check(GOOD, "test_one", POLICY).ok


def test_gen_test_path():
    assert checks.gen_test_path("test_x") == "tests_gen/test_x.py"


# --------------------------------------------------------------------------------- passes_on_original

def test_passes_on_original_accepts_correct_test(ws):
    res = checks.passes_on_original(ws, GOOD, "test_one", POLICY, timeout_s=60)
    assert res.ok and res.status == "passed" and res.run.n_passed == 1


def test_passes_on_original_rejects_wrong_expectation_with_reason(ws):
    res = checks.passes_on_original(ws, WRONG, "test_one", POLICY, timeout_s=60)
    assert not res.ok and res.status == "failed"
    assert "test_one" in res.reason and "assert" in res.reason.lower()


def test_malicious_test_is_blocked_before_execution(ws, tmp_path):
    marker = tmp_path / "pwned"
    code = f"import os\n\ndef test_one():\n    os.system('touch {marker}')\n"
    res = checks.passes_on_original(ws, code, "test_one", POLICY, timeout_s=60)
    assert not res.ok and res.status == "rejected_static" and res.run is None
    assert "[import]" in res.reason
    assert not marker.exists()


def test_infinite_loop_is_killed_by_timeout(ws):
    code = "from solution import add_if_pos\n\ndef test_one():\n    while True:\n        pass\n"
    res = checks.passes_on_original(ws, code, "test_one", POLICY, timeout_s=2)
    assert not res.ok and res.status == "timeout"
    assert "time limit" in res.reason


def test_file_without_the_named_test_running_is_rejected(ws):
    code = ("import pytest\nfrom solution import add_if_pos\n\n"
            "@pytest.mark.skip(reason='x')\ndef test_one():\n    assert add_if_pos(1, 3) == 4\n")
    res = checks.passes_on_original(ws, code, "test_one", POLICY, timeout_s=60)
    assert not res.ok and res.status == "test_missing"


def test_second_test_function_or_test_class_is_rejected_statically():
    two = GOOD + "\ndef test_two():\n    assert add_if_pos(1, 1) == 2\n"
    res = checks.static_check(two, "test_one", POLICY)
    assert not res.ok and "[structure]" in res.reason and "test_two" in res.reason
    cls = GOOD + "\nclass TestMore:\n    def test_x(self):\n        pass\n"
    assert "TestMore" in checks.static_check(cls, "test_one", POLICY).reason
    helper = GOOD + "\ndef _helper():\n    return 1\n"
    assert checks.static_check(helper, "test_one", POLICY).ok


def test_parametrized_test_counts_as_the_named_test(ws):
    code = ("import pytest\nfrom solution import add_if_pos\n\n"
            "@pytest.mark.parametrize('a,b,r', [(1, 3, 4), (-1, 3, 3)])\n"
            "def test_one(a, b, r):\n    assert add_if_pos(a, b) == r\n")
    assert checks.passes_on_original(ws, code, "test_one", POLICY, timeout_s=60).ok
    bad = code.replace("(-1, 3, 3)", "(-1, 3, 99)")
    res = checks.passes_on_original(ws, bad, "test_one", POLICY, timeout_s=60)
    assert not res.ok and res.status == "failed"


def test_base_test_name_strips_module_and_params():
    assert checks.base_test_name("tests_gen.test_x::test_x[1-2]") == "test_x"
    assert checks.base_test_name("m::test_y") == "test_y"


def test_original_workspace_is_not_modified(ws):
    before = sorted(p.relative_to(ws) for p in ws.rglob("*"))
    checks.passes_on_original(ws, GOOD, "test_one", POLICY, timeout_s=60)
    assert sorted(p.relative_to(ws) for p in ws.rglob("*")) == before


# ------------------------------------------------------------------------------------ fails_on_mutant

def test_fails_on_targeted_mutant(ws, mutmut_run):
    target = _survivor(mutmut_run, "a > 1")
    res = checks.fails_on_mutant(ws, GOOD, "test_one", POLICY, mutmut_run.mutated_source, target.name, 60)
    assert res.ok and res.status == "failed"


def test_equivalent_mutant_is_not_killed_and_reason_says_so(ws, mutmut_run):
    eq = _survivor(mutmut_run, "a >= 0")
    res = checks.fails_on_mutant(ws, GOOD, "test_one", POLICY, mutmut_run.mutated_source, eq.name, 60)
    assert not res.ok and res.status == "passed"
    assert "does not distinguish" in res.reason


def test_fails_on_mutant_blocks_malicious_code(ws, mutmut_run):
    target = _survivor(mutmut_run, "a > 1")
    res = checks.fails_on_mutant(ws, "def test_one():\n    eval('1')\n", "test_one", POLICY,
                                 mutmut_run.mutated_source, target.name, 60)
    assert res.status == "rejected_static" and res.run is None


def test_fails_on_mutant_needs_a_mutant_name(ws, mutmut_run):
    with pytest.raises(ValueError):
        checks.fails_on_mutant(ws, GOOD, "test_one", POLICY, mutmut_run.mutated_source, "", 60)


def test_timeout_on_mutant_counts_as_kill(ws):
    # Hand-written trampolined source: the "mutant" loops forever, the original returns normally.
    src = ("import os\n\ndef add_if_pos(a, b):\n"
           "    if os.environ.get('MUTANT_UNDER_TEST') == 'm1':\n        while True:\n            pass\n"
           "    return a + b if a > 0 else b\n")
    res = checks.fails_on_mutant(ws, GOOD, "test_one", POLICY, src, "m1", timeout_s=2)
    assert res.ok and res.status == "timeout"


# ------------------------------------------------------------------------------------------- flaky

def test_deterministic_test_is_not_flaky(ws):
    res = checks.is_flaky(ws, GOOD, "test_one", POLICY, timeout_s=60, n=3)
    assert res.flaky is False and len(res.runs) == 3
    assert all(r == res.runs[0] for r in res.runs)


def test_changing_outcomes_are_reported_as_flaky(ws):
    outcomes = iter(["passed", "failed", "passed"])

    def scripted(stage, paths, timeout_s):
        o = next(outcomes)
        return PytestRun(status=o, returncode=0, duration_s=0.0, tests=[TestOutcome("t::test_one", o)])

    res = checks.is_flaky(ws, GOOD, "test_one", POLICY, timeout_s=60, runner=scripted)
    assert res.flaky is True and [r["t::test_one"] for r in res.runs] == ["passed", "failed", "passed"]


def test_flaky_check_rejects_unsafe_code_without_running(ws):
    def never(*a, **k):
        raise AssertionError("must not run")

    res = checks.is_flaky(ws, "import os\n\ndef test_one():\n    pass\n", "test_one", POLICY, 60, runner=never)
    assert res.rejected and res.flaky is False


def test_flaky_needs_two_runs(ws):
    with pytest.raises(ValueError):
        checks.is_flaky(ws, GOOD, "test_one", POLICY, 60, n=1)


# -------------------------------------------------------------------------------- sandbox limits

def _raw_ws(tmp_path, code):
    w = tmp_path / "raw"
    w.mkdir()
    (w / "test_x.py").write_text(code)
    return w


def test_file_size_limit_stops_large_writes(tmp_path):
    # Written without the AST filter on purpose: this checks the sandbox layer on its own.
    w = _raw_ws(tmp_path, "def test_big():\n    with open('big.bin', 'wb') as f:\n        f.write(b'0' * (4 * 1024 * 1024))\n")
    run = run_pytest(w, ["test_x.py"], timeout_s=30, max_file_bytes=1024 * 1024)
    assert run.status != "passed"


def test_cpu_limit_is_applied(tmp_path):
    w = _raw_ws(tmp_path, "import resource\n\ndef test_limits():\n"
                          "    assert resource.getrlimit(resource.RLIMIT_CPU)[0] == 13\n"
                          "    assert resource.getrlimit(resource.RLIMIT_FSIZE)[0] == 2048\n")
    run = run_pytest(w, ["test_x.py"], timeout_s=10, max_file_bytes=2048, cpu_margin_s=3)
    assert run.status == "passed", run.output_tail
