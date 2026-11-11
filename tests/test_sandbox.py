"""Unit tests for the minimal pytest sandbox (extended in M4)."""

from __future__ import annotations

import os
from pathlib import Path

from mgtg.validate.sandbox import build_env, run_pytest


def _ws(tmp_path: Path, test_code: str, name: str = "test_x.py") -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "solution.py").write_text("def f():\n    return 1\n")
    (ws / name).write_text(test_code)
    return ws


def test_passing_and_failing_tests_are_reported_per_test(tmp_path):
    ws = _ws(tmp_path, "from solution import f\ndef test_ok():\n    assert f() == 1\ndef test_bad():\n    assert f() == 2\n")
    run = run_pytest(ws, ["test_x.py"], timeout_s=60)
    assert run.status == "failed"
    outcomes = {t.nodeid.split("::")[-1]: t.outcome for t in run.tests}
    assert outcomes == {"test_ok": "passed", "test_bad": "failed"}
    assert run.n_passed == 1 and run.n_failed == 1


def test_infinite_loop_is_killed_by_timeout(tmp_path):
    ws = _ws(tmp_path, "def test_loop():\n    while True:\n        pass\n")
    run = run_pytest(ws, ["test_x.py"], timeout_s=2)
    assert run.status == "timeout"
    assert run.returncode is None


def test_original_workspace_is_not_modified(tmp_path):
    ws = _ws(tmp_path, "def test_write():\n    open('created.txt', 'w').write('x')\n")
    run = run_pytest(ws, ["test_x.py"], timeout_s=60)
    assert run.status == "passed"
    assert not (ws / "created.txt").exists()


def test_child_does_not_see_secret_env_vars(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    ws = _ws(tmp_path, "import os\ndef test_env():\n    assert 'ANTHROPIC_API_KEY' not in os.environ\n"
                       "    assert 'HTTPS_PROXY' not in os.environ\n")
    assert run_pytest(ws, ["test_x.py"], timeout_s=60).status == "passed"


def test_extra_env_is_passed_through(tmp_path):
    ws = _ws(tmp_path, "import os\ndef test_env():\n    assert os.environ['MUTANT_UNDER_TEST'] == 'm.x__mutmut_1'\n")
    run = run_pytest(ws, ["test_x.py"], timeout_s=60, extra_env={"MUTANT_UNDER_TEST": "m.x__mutmut_1"})
    assert run.status == "passed"


def test_no_tests_collected(tmp_path):
    ws = _ws(tmp_path, "x = 1\n")
    assert run_pytest(ws, ["test_x.py"], timeout_s=60).status == "no_tests"


def test_collection_error_is_error_status(tmp_path):
    ws = _ws(tmp_path, "def test_(:\n")
    run = run_pytest(ws, ["test_x.py"], timeout_s=60)
    assert run.status == "error"
    assert "SyntaxError" in run.output_tail


def test_build_env_is_minimal(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN", "x")
    env = build_env(tmp_path)
    assert "SECRET_TOKEN" not in env
    assert env["HOME"] == str(tmp_path)
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
    assert not any(k.lower().endswith("_proxy") for k in env)
    assert set(env) <= set(build_env(tmp_path, {"A": "1"})) and build_env(tmp_path, {"A": "1"})["A"] == "1"
    assert os.environ.get("SECRET_TOKEN") == "x"  # parent env untouched


def test_realworld_subjects_are_not_implemented_yet(tmp_path):
    import pytest

    from mgtg.subjects.realworld import build_workspaces

    with pytest.raises(NotImplementedError, match="M9"):
        build_workspaces(tmp_path)
