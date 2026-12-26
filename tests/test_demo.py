"""Replay demo: cache only, stops on a miss, writes nothing under results/ or workspaces/ (real sandbox and mutmut)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import requests
from test_generators import FIXED, GOOD, KILLER, POLICY, SAME, SOLUTION, WRONG, kind_of

from mgtg import demo
from mgtg.config import load_config
from mgtg.generators.common import GenContext, GenSettings
from mgtg.generators.m2_mutation_guided import run_m2
from mgtg.llm.base import Completion, RunLogger
from mgtg.llm.factory import make_client

CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
CUT = "HumanEval_0"
ESCAPE = {**GOOD, "test_code": GOOD["test_code"] + "    # \x1b[2J\n"}
REPLIES = {"initial": {"tests": [ESCAPE, WRONG]}, "repair": FIXED, "more": {"tests": [SAME]}}


def record(base: Path, which: str) -> dict:
    """Run M2 once with scripted answers through the real client, which fills the project's response cache."""
    cfg = load_config(base / "config.yaml")
    client = make_client(cfg, which, None, base)

    def answer(messages, schema, seed):
        kind = kind_of(messages)
        if kind == "kill":     # `a >= 0` is equivalent and survives; `a > 1` is killed by KILLER
            diff = messages[-1]["content"].split("<mutant_diff>")[1]
            reply = {"analysis": "a = 1", "test": KILLER if "a > 1" in diff else SAME}
        else:
            reply = REPLIES[kind]
        return Completion(text=json.dumps(reply), input_tokens=10, output_tokens=5, latency_s=0.1, model=client.model)

    client._complete = answer
    if which == "open":
        client.session = demo._NoSession()
    ws = base / "recording" / CUT
    shutil.copytree(base / "workspaces" / "humaneval" / CUT, ws)
    logger = client.logger = RunLogger(base / "recording" / "logs")
    return run_m2(GenContext(workspace=ws, cut_id="HumanEval/0", entry_point="add_if_pos", client=client, policy=POLICY,
                             settings=GenSettings.from_config(cfg, 1), logger=logger, label="m2", run_id="rec"))


@pytest.fixture
def project(tmp_path, monkeypatch):
    base = tmp_path / "project"
    ws = base / "workspaces" / "humaneval" / CUT
    (ws / "tests_m0").mkdir(parents=True)
    (ws / "solution.py").write_text(SOLUTION)
    (ws / "tests_m0" / "test_ref.py").write_text("from solution import add_if_pos\n\ndef test_ref():\n"
                                                 "    assert add_if_pos(2, 3) == 5\n")
    (ws / "meta.json").write_text(json.dumps({"task_id": "HumanEval/0", "entry_point": "add_if_pos"}))
    text = CONFIG.read_text()
    assert "\n  B: 15" in text
    (base / "config.yaml").write_text(text.replace("\n  B: 15", "\n  B: 6"))     # a small budget keeps the test short
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(demo.tempfile, "tempdir", str(temp))
    return base


@pytest.fixture
def no_model(monkeypatch):
    """Any attempt to reach a model fails the test."""
    import anthropic

    def contacted(*args, **kwargs):
        pytest.fail("the demo tried to contact a model")
    monkeypatch.setattr(requests.Session, "request", contacted)
    monkeypatch.setattr(anthropic, "Anthropic", contacted)


def snapshot(base: Path) -> dict[str, tuple[int, bytes]]:
    return {p.relative_to(base).as_posix(): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else b"")
            for d in ("results", "workspaces") for p in sorted((base / d).rglob("*"))}


def run(base: Path, *args: str) -> int:
    return demo.main(["--config", str(base / "config.yaml"), "--cut", CUT, *args])


@pytest.mark.parametrize("which", ["open", "closed"])
def test_demo_replays_from_the_cache_only_and_writes_nothing_in_the_project(project, no_model, monkeypatch, capsys, which):
    recorded = record(project, which)
    cells = project / "results" / "experiment" / f"{which}_main" / "cells"
    cells.mkdir(parents=True)
    (cells / f"{CUT}__M2__{which}__s1.json").write_text(json.dumps(recorded))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    (project / ".env").write_text("ANTHROPIC_API_KEY=not-a-key\n")
    before = snapshot(project)

    assert run(project, "--model", which) == 0

    assert snapshot(project) == before
    assert "ANTHROPIC_API_KEY" not in os.environ          # the project's .env is not read
    out = capsys.readouterr().out
    assert "NOT CACHED" not in out
    assert out.count("Answer: CACHED") == recorded["budget"]["calls_used"]
    assert "NO: " in out and "(repair 1)" in out          # WRONG fails on the original and is repaired
    assert "Surviving mutant chosen as target" in out and "Target mutant:       KILLED" in out
    assert "same MS, calls and mutant outcomes" in out
    assert "\x1b" not in out                              # escape sequences in generated code are not printed


def test_demo_reports_a_difference_from_the_recorded_run(project, no_model, capsys):
    recorded = record(project, "open")
    recorded["final"]["ms"] = -1
    cells = project / "results" / "experiment" / "open_main" / "cells"
    cells.mkdir(parents=True)
    (cells / f"{CUT}__M2__open__s1.json").write_text(json.dumps(recorded))
    assert run(project) == 0
    assert "DIFFERS in MS\n" in capsys.readouterr().out


@pytest.mark.parametrize("which", ["open", "closed"])
def test_demo_aborts_on_a_cache_miss(project, no_model, capsys, which):
    assert run(project, "--model", which) == demo.EXIT_CACHE_MISS
    assert not (project / "results").exists()             # not even the cache directory is created
    err = capsys.readouterr().err
    assert "call 1 (initial_suite)" in err and "No model was called" in err


def test_demo_aborts_when_a_later_answer_is_missing(project, no_model, capsys):
    record(project, "open")
    for f in (project / "results" / "cache" / "open").glob("*.json"):
        if '"analysis' in json.loads(f.read_text())["text"]:
            f.unlink()
    before = snapshot(project)
    assert run(project) == demo.EXIT_CACHE_MISS
    assert snapshot(project) == before
    assert "(kill_mutant)" in capsys.readouterr().err


def test_missing_workspace_is_reported(project, capsys):
    assert demo.main(["--config", str(project / "config.yaml"), "--cut", "7"]) == demo.EXIT_USAGE
    assert "mgtg.subjects.humaneval" in capsys.readouterr().err


@pytest.mark.parametrize("args, cell", [
    ([], ("HumanEval_126", "M2", "open", 2)),
    (["--model", "closed"], ("HumanEval_134", "M2", "closed", 1)),
    (["--cut", "HumanEval_43", "--method", "M1"], ("HumanEval_43", "M1", "open", 1)),
    (["--seed", "3"], ("HumanEval_126", "M2", "open", 3)),
])
def test_cell_choice_is_printed(monkeypatch, capsys, args, cell):
    seen = []
    monkeypatch.setattr(demo, "run_demo", lambda cfg, base, *a: seen.append(a[:4]))
    assert demo.main(["--config", str(CONFIG), *args]) == 0
    assert seen == [cell]
    assert "Chosen cell: {}__{}__{}__s{}".format(*cell) in capsys.readouterr().out


def test_pause_waits_and_goes_on_without_a_terminal():
    asked = []
    demo.Console(pause=True, ask=asked.append).step()
    demo.Console(pause=False, ask=asked.append).step()
    assert len(asked) == 1

    def closed(_):
        raise EOFError
    ui = demo.Console(pause=True, ask=closed)
    ui.step()
    assert ui.pause is False
