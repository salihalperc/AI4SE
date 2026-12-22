"""Tests for the M6 experiment runner, metrics, coverage tool and post-hoc MS-vs-calls (fake LLMs, tiny CUTs)."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from mgtg.config import load_config
from mgtg.experiment import coverage_tool, metrics as mx, posthoc, runner
from mgtg.generators import pilot
from mgtg.llm.base import Completion, LLMClient
from mgtg.llm.spend import SpendCapReached
from mgtg.mutation.runner import Mutant, MutmutRun
from mgtg.validate.sandbox import PytestRun, TestOutcome

ROOT = Path(__file__).resolve().parents[1]
SOLUTION = ('def add_if_pos(a, b):\n    """Return a + b if a is positive, else b."""\n'
            "    if a > 0:\n        return a + b\n    return b\n")


def _t(name: str, body: str) -> dict:
    return {"test_name": name, "test_code": f"from solution import add_if_pos\n\ndef {name}():\n{body}",
            "target_behavior": "x"}


class FakeLLM(LLMClient):
    """Suite calls: two valid tests named after the call's seed. Kill calls: a test that kills `a > 1`."""
    provider = "fake"

    def __init__(self, **kw):
        super().__init__(model="fake-1", temperature=None, **kw)

    def _complete(self, messages, schema, seed):
        last = messages[-1]["content"]
        if "<mutant_diff>" in last:
            body = {"analysis": "a = 1", "test": _t(f"test_kill_{seed}", "    assert add_if_pos(1, 3) == 4\n")}
        else:
            body = {"tests": [_t(f"test_pos_{seed}", "    assert add_if_pos(2, 3) == 5\n"),
                              _t(f"test_neg_{seed}", "    assert add_if_pos(-1, 3) == 3\n")]}
        return Completion(text=json.dumps(body), input_tokens=100, output_tokens=40, latency_s=0.2, model="fake-1")


def _config_text(B: int = 3) -> str:
    text = (ROOT / "config.yaml").read_text()
    return text.replace("  B: 15 ", f"  B: {B} ", 1)


@pytest.fixture
def base(tmp_path) -> Path:
    (tmp_path / "config.yaml").write_text(_config_text())
    shutil.copy(ROOT / "requirements.txt", tmp_path / "requirements.txt")
    for i in (0, 1):
        ws = tmp_path / "workspaces" / "humaneval" / f"HumanEval_{i}"
        (ws / "tests_m0").mkdir(parents=True)
        (ws / "solution.py").write_text(SOLUTION)
        (ws / "tests_m0" / "test_ref.py").write_text("from solution import add_if_pos\n\ndef test_ref():\n"
                                                     "    assert add_if_pos(2, 3) == 5\n")
        (ws / "meta.json").write_text(json.dumps({"task_id": f"HumanEval/{i}", "entry_point": "add_if_pos"}))
    sel = tmp_path / "results" / "experiment" / "selection.json"
    sel.parent.mkdir(parents=True)
    sel.write_text(json.dumps({"sets": {"S65": ["HumanEval_0", "HumanEval_1"], "S20": ["HumanEval_0"]},
                               "use": {"closed": "S65", "open": "S20", "M0": "S65"}}))
    return tmp_path


@pytest.fixture
def fake_llm(monkeypatch):
    from mgtg.llm.base import ResponseCache

    def make(cfg, which, logger, base, use_cache=True, **kw):   # like factory.make_client: cache per model kind
        return FakeLLM(logger=logger, cache=ResponseCache(base / cfg.paths.cache / which) if use_cache else None)
    monkeypatch.setattr(pilot, "make_client", make)


# ------------------------------------------------------------------------------------------ planning

def test_plan_cells_orders_seed_cut_method_and_runs_m0_once():
    plan = runner.plan_cells(["A", "B"], [1, 2], ["M0", "M1", "M2"], "open")
    assert plan[:3] == [("A", "M0", 1), ("A", "M1", 1), ("A", "M2", 1)]
    assert [p for p in plan if p[1] == "M0"] == [("A", "M0", 1), ("B", "M0", 1)]
    assert plan[-2:] == [("B", "M1", 2), ("B", "M2", 2)] and len(plan) == 10
    assert runner.plan_cells(["A"], [3], ["M2"], "open") == [("A", "M2", 3)]
    assert runner.cell_key("A", "M0", "open", 2) == "A__M0"
    assert runner.cell_key("A", "M2", "closed", 2) == "A__M2__closed__s2"


def test_resolve_tasks_defaults_to_the_models_set_and_refuses_outsiders():
    sel = {"sets": {"S65": ["HumanEval_1", "HumanEval_2"], "S20": ["HumanEval_2"]}, "use": {"open": "S20", "closed": "S65"}}
    assert runner.resolve_tasks(sel, "open", None, None) == ("S20", ["HumanEval_2"])
    assert runner.resolve_tasks(sel, "closed", None, ["HumanEval/1"]) == ("S65", ["HumanEval_1"])
    assert runner.resolve_tasks(sel, "open", "S65", ["2"]) == ("S65", ["HumanEval_2"])
    with pytest.raises(ValueError, match="not in subject set S20"):
        runner.resolve_tasks(sel, "open", None, ["HumanEval_1"])


def test_preflight_open_reports_unreachable_missing_model_and_digest():
    def down(url, timeout):
        raise ConnectionError("refused")
    ok, msg, _ = runner.preflight_open("http://x", "m:7b", get=down)
    assert not ok and "not reachable" in msg

    def tags_only(models):
        def get(url, timeout):
            body = {"models": models} if url.endswith("/api/tags") else {"version": "9.9"}
            return SimpleNamespace(json=lambda: body)
        return get
    ok, msg, _ = runner.preflight_open("http://x", "m:7b", get=tags_only([{"name": "other"}]))
    assert not ok and "not present" in msg and "other" in msg
    ok, _, info = runner.preflight_open("http://x", "m:7b", get=tags_only([{"name": "m:7b", "digest": "abc"}]))
    assert ok and info["digest"] == "abc" and info["version"] == "9.9"


# ------------------------------------------------------------------------------------------ metrics

def _run(outcomes: dict[str, str], status="passed", artifacts=None) -> PytestRun:
    return PytestRun(status=status, returncode=0, duration_s=0.1,
                     tests=[TestOutcome(k, v) for k, v in outcomes.items()], artifacts=artifacts or {})


def test_flakiness_separates_flaky_from_always_failing():
    seq = iter([{"a": "passed", "b": "failed", "c": "passed"}, {"a": "failed", "b": "failed", "c": "passed"},
                {"a": "passed", "b": "error", "c": "passed"}])
    res = mx.flakiness(Path("."), ["t"], 3, 10, 1, runner=lambda *a, **k: _run(next(seq)))
    assert res["flaky_tests"] == ["a"] and res["always_failing"] == ["b"] and res["n_tests"] == 3
    assert mx.flakiness(Path("."), [], 3, 10, 1)["runs"] == 0


def test_coverage_parse_and_measure_paths():
    report = json.dumps({"files": {"/tmp/x/solution.py": {"summary": {
        "num_statements": 4, "covered_lines": 3, "num_branches": 2, "covered_branches": 1}, "missing_lines": [5]}}})
    r = coverage_tool.parse_report(report)
    assert r["line_coverage"] == 0.75 and r["branch_coverage"] == 0.5 and r["missing_lines"] == [5]
    assert coverage_tool.parse_report(json.dumps({"files": {}}))["status"] == "no_data"
    assert coverage_tool.measure(Path("."), [], 10)["status"] == "no_tests"
    seen = {}

    def fake(ws, paths, **kw):
        seen.update(kw)
        return _run({}, status="error")
    out = coverage_tool.measure(Path("."), ["t.py"], 10, runner=fake)
    assert out["status"] == "pytest_error" and out["line_coverage"] is None
    assert "--cov-branch" in seen["extra_args"] and seen["collect"] == (coverage_tool.REPORT,)
    ok = coverage_tool.measure(Path("."), ["t.py"], 10, runner=lambda *a, **k: _run({}, artifacts={coverage_tool.REPORT: report}))
    assert ok["status"] == "ok" and ok["pytest_status"] == "passed"


def test_coverage_measure_real_sandbox_run(base):
    ws = base / "workspaces" / "humaneval" / "HumanEval_0"
    r = coverage_tool.measure(ws, ["tests_m0"], 60)
    assert r["status"] == "ok" and r["statements"] > 0 and 0 < r["line_coverage"] < 1   # `return b` never runs
    assert r["branches"] == 2 and r["covered_branches"] == 1


def _gen_cell(n_killed=2):
    return {"method": "M2", "budget": {"calls_used": 3}, "calls_per_phase": {"initial": 1, "targeting": 2},
            "llm": {"calls": 3, "cached_calls": 1, "input_tokens": 300, "output_tokens": 60, "tokens_unknown": False},
            "timing": {"wall_clock_s": 5.0, "uncached_equivalent_s": 6.0},
            "tests": {"generated": 4, "first_attempt_valid": 2, "final_valid": 3, "repair_calls": 1,
                      "valid_after_repair": 1},
            "final": {"n_killed": n_killed, "ms": 0.5, "n_mutants": 4}}


def test_llm_metrics_counts_refusals_truncations_cost_and_per_killed():
    calls = [{"cached": True, "purpose": "initial_suite", "stop_reason": "end_turn", "provider_meta": {"spend_id": "x"}},
             {"cached": False, "purpose": "kill_mutant", "stop_reason": "refusal", "input_tokens": 10,
              "output_tokens": 5, "provider_meta": {"spend_id": "a"}},
             {"cached": False, "purpose": "kill_mutant", "stop_reason": "max_tokens", "input_tokens": 20,
              "output_tokens": 7, "provider_meta": {"spend_id": "b"}}]
    costs = {"a": {"cost_usd": 0.25}, "b": {"cost_usd": 0.5}, "x": {"cost_usd": 9.0}}
    m = mx.llm_metrics(_gen_cell(), calls, costs)
    assert m["live_calls"] == 2 and m["live_input_tokens"] == 30
    assert m["refused_by_purpose"] == {"kill_mutant": 1} and m["truncated_by_purpose"] == {"kill_mutant": 1}
    assert m["usd"] == 0.75 and m["usd_calls_without_ledger_entry"] == 0   # the cache replay costs nothing
    assert m["validity"]["first_attempt_rate"] == 0.5 and m["validity"]["after_repair_rate"] == 0.75
    pk = m["per_killed_mutant"]
    assert pk["calls"] == 1.5 and pk["tokens"] == 180 and pk["usd"] == 0.375
    open_m = mx.llm_metrics(_gen_cell(n_killed=0), calls, None)
    assert "usd" not in open_m and open_m["per_killed_mutant"]["calls"] is None
    row = mx.csv_row({"method": "M2", "cut_id": "T/0", "metrics": m, "targeting_end": {"ms": 0.25}, "suite_files": ["a"]})
    assert row["usd"] == 0.75 and row["calls_targeting"] == 2 and row["ms_targeting_end"] == 0.25 and row["tests_kept"] == 1


def test_ledger_helpers_skip_cut_lines(tmp_path):
    p = tmp_path / "spend.jsonl"
    assert mx.ledger_records(p) == [] and mx.ledger_costs(p) == {}
    p.write_text('{"event": "pending", "id": "a"}\n{"event": "completed", "id": "a", "cost_usd": 0.1}\n{"event": "comp')
    assert mx.ledger_costs(p) == {"a": {"event": "completed", "id": "a", "cost_usd": 0.1}}


# ------------------------------------------------------------------------------------------ running

def test_run_experiment_end_to_end_resume_and_csv(base, fake_llm):
    cfg = load_config(base / "config.yaml")
    out = base / "results" / "experiment" / "t"
    plan = runner.plan_cells(["HumanEval_0"], [1], ["M0", "M1", "M2"], "open")
    logs = []
    assert runner.run_experiment(cfg, base, out, plan, "open", "run_a", log=logs.append) == "done"
    names = sorted(p.name for p in (out / "cells").glob("*.json"))
    assert names == ["HumanEval_0__M0.json", "HumanEval_0__M1__open__s1.json", "HumanEval_0__M2__open__s1.json"]
    m0 = json.loads((out / "cells" / names[0]).read_text())
    m1 = json.loads((out / "cells" / names[1]).read_text())
    m2 = json.loads((out / "cells" / names[2]).read_text())
    assert m0["metrics"]["coverage"]["status"] == "ok" and m0["metrics"]["flakiness"]["runs"] == 3
    assert m1["metrics"]["calls"] == 3 and m1["metrics"]["coverage"]["line_coverage"] == 1.0
    assert m1["metrics"]["mutant_status"] == m1["final"]["mutant_status"] and "_attempt_event" not in m1
    assert m2["llm"]["cached_calls"] >= 1                 # M2's initial call replays M1's (D22)
    assert (out / "suites" / "HumanEval_0" / "m1_open_s1").is_dir()
    events = [json.loads(l) for l in (out / "attempts.jsonl").read_text().splitlines()]
    assert [e["event"] for e in events].count("finished") == 2
    assert all(e["log_dir"].startswith("results/runs/run_a/HumanEval_0__M") for e in events)

    # resume: nothing re-runs
    assert runner.run_experiment(cfg, base, out, plan, "open", "run_b", log=logs.append) == "done"
    assert sum("exists, skipped" in l for l in logs) == 3
    assert runner.write_cells_csv(out) == 3
    rows = list(csv.DictReader(open(out / "cells.csv")))
    assert {r["method"] for r in rows} == {"M0", "M1", "M2"} and rows[1]["calls"] == "3"


def test_run_experiment_stops_on_spend_cap(base, monkeypatch):
    cfg = load_config(base / "config.yaml")
    out = base / "results" / "experiment" / "t"

    def boom(**kw):
        raise SpendCapReached("cap")
    monkeypatch.setattr(runner, "run_tracked_gen_cell", boom)
    msgs = []
    assert runner.run_experiment(cfg, base, out, [("HumanEval_0", "M1", 1)], "closed", "r", log=msgs.append) == "spend_cap"
    assert "STOPPED" in msgs[-1] and not list((out / "cells").glob("*.json"))


def test_main_preflight_failure_touches_no_file(base, monkeypatch, capsys):
    monkeypatch.setattr(runner, "preflight_open", lambda url, model: (False, "Ollama is not reachable", {}))
    rc = runner.main(["--config", str(base / "config.yaml"), "--model", "open", "--run-name", "x"])
    assert rc == runner.EXIT_PREFLIGHT and "not reachable" in capsys.readouterr().out
    assert not (base / "results" / "experiment" / "x").exists()
    rc = runner.main(["--config", str(base / "config.yaml"), "--model", "open", "--run-name", "x", "--tasks", "HumanEval_1"])
    assert rc == runner.EXIT_PREFLIGHT and not (base / "results" / "experiment" / "x").exists()


def test_main_closed_needs_key_then_approval_and_prints_estimate(base, monkeypatch, capsys):
    monkeypatch.setattr(runner, "api_key_present", lambda b: False)
    args = ["--config", str(base / "config.yaml"), "--model", "closed", "--run-name", "c"]
    assert runner.main(args) == runner.EXIT_NO_KEY
    monkeypatch.setattr(runner, "api_key_present", lambda b: True)
    seen = {}

    def fake_est(cfg, b, pilot_dir, n):
        seen["n"] = n
        return {"pilot": "p", "pilot_task_seeds": 3, "mean_usd_per_task_seed": 0.01, "estimate_usd": 0.01 * n,
                "pilot_truncated_kill_calls": 6, "d31_extra_output_tokens": 18432, "adjusted_usd_per_task_seed": 0.02,
                "adjusted_estimate_usd": 0.02 * n, "upper_bound_usd": 9.0, "upper_bound_basis": "b", "n_task_seeds": n}
    monkeypatch.setattr(runner, "estimate_from_pilot", fake_est)
    assert runner.main(args) == runner.EXIT_NOT_APPROVED
    text = capsys.readouterr().out
    cfg_cap = load_config(base / "config.yaml").spending.experiment_max_cost_usd
    assert seen["n"] == 2 * 3 and "D31-adjusted" in text and f"${cfg_cap:.2f}" in text and "nothing was sent" in text
    assert not (base / "results" / "experiment" / "c").exists()


def test_main_open_run_writes_manifest_cells_and_csv(base, fake_llm, monkeypatch, capsys):
    monkeypatch.setattr(runner, "preflight_open", lambda url, model: (True, "ok", {"version": "1", "digest": "d"}))
    args = ["--config", str(base / "config.yaml"), "--model", "open", "--run-name", "smoke", "--seeds", "1",
            "--methods", "M0", "M1", "--note", "test box"]
    assert runner.main(args) == 0
    out = base / "results" / "experiment" / "smoke"
    (entry,) = json.loads((out / "manifest.json").read_text())["runs"]
    assert entry["ollama"]["digest"] == "d" and entry["subjects"] == "S20" and entry["tasks"] == ["HumanEval_0"]
    assert entry["packages"]["mutmut"] == "3.8.1" and set(entry["prompts"]) >= {"m1_suite_v4", "m2_kill_mutant_v4"}
    assert entry["output_caps"]["kill"] == 4096 and entry["hardware_note"] == "test box"
    assert entry["hardware"]["cpu_count"] and len(entry["config_sha256"]) == 64
    assert (out / "cells.csv").exists() and len(list((out / "cells").glob("*.json"))) == 2
    assert runner.main(["--config", str(base / "config.yaml"), "--run-name", "smoke", "--report-only"]) == 0
    assert runner.main(["--config", str(base / "config.yaml"), "--run-name", "none", "--report-only"]) == 1


# ------------------------------------------------------------------------------------------ D36 options

def test_resolve_tasks_exclude_drops_cuts_and_refuses_outsiders():
    sel = {"sets": {"S65": ["HumanEval_1", "HumanEval_2", "HumanEval_3"]}, "use": {"closed": "S65"}}
    assert runner.resolve_tasks(sel, "closed", None, None, ["HumanEval/2"]) == ("S65", ["HumanEval_1", "HumanEval_3"])
    assert runner.resolve_tasks(sel, "closed", None, ["1", "2"], ["2"]) == ("S65", ["HumanEval_1"])
    assert runner.resolve_tasks(sel, "closed", None, None, []) == runner.resolve_tasks(sel, "closed", None, None)
    with pytest.raises(ValueError, match="HumanEval_9"):
        runner.resolve_tasks(sel, "closed", None, None, ["HumanEval_9"])


def test_with_max_children_overrides_only_that_field(base):
    cfg = load_config(base / "config.yaml")
    assert runner.with_max_children(cfg, None) is cfg
    cfg2 = runner.with_max_children(cfg, 3)
    assert cfg2.mutation.max_children == 3 and cfg.mutation.max_children is None
    assert cfg2.mutation.model_dump(exclude={"max_children"}) == cfg.mutation.model_dump(exclude={"max_children"})
    assert cfg2.model_dump(exclude={"mutation"}) == cfg.model_dump(exclude={"mutation"})


def test_main_rejects_non_positive_max_children(base):
    with pytest.raises(SystemExit):
        runner.main(["--config", str(base / "config.yaml"), "--model", "open", "--run-name", "x",
                     "--mutmut-max-children", "0"])


def _spy_mutmut(monkeypatch) -> list:
    """Record max_children of every mutmut run (M0 in pilot, M1/M2 in generators.common); real mutmut still runs."""
    from mgtg.generators import common
    from mgtg.mutation.runner import run_mutmut as real
    seen = []

    def spy(*a, **k):
        seen.append(k["max_children"] if "max_children" in k else (a[4] if len(a) > 4 else None))
        return real(*a, **k)
    monkeypatch.setattr(pilot, "run_mutmut", spy)
    monkeypatch.setattr(common, "run_mutmut", spy)
    return seen


@pytest.mark.parametrize("extra, max_children, cuts", [
    ([], None, ["HumanEval_0", "HumanEval_1"]),
    (["--exclude-cuts", "HumanEval_0", "--mutmut-max-children", "2"], 2, ["HumanEval_1"]),
])
def test_main_d36_options_reach_mutmut_and_the_manifest(base, fake_llm, monkeypatch, extra, max_children, cuts):
    monkeypatch.setattr(runner, "preflight_open", lambda url, model: (True, "ok", {"version": "1", "digest": "d"}))
    seen = _spy_mutmut(monkeypatch)
    args = ["--config", str(base / "config.yaml"), "--model", "open", "--subjects", "S65", "--run-name", "d36",
            "--seeds", "1", *extra]
    assert runner.main(args) == 0
    out = base / "results" / "experiment" / "d36"
    (entry,) = json.loads((out / "manifest.json").read_text())["runs"]
    assert entry["tasks"] == cuts and entry["mutmut_max_children"] == max_children
    assert entry["mutation"]["max_children"] == max_children
    assert entry["exclude_cuts"] == ([] if max_children is None else ["HumanEval_0"])
    assert sorted({p.name.split("__")[0] for p in (out / "cells").glob("*.json")}) == cuts
    assert len(list((out / "cells").glob("*.json"))) == 3 * len(cuts)
    assert seen and set(seen) == {max_children}       # M0, every M2 round and every final score


def test_manifest_entry_closed_records_sdk_api_version_and_cap(base):
    cfg = load_config(base / "config.yaml")
    e = runner.manifest_entry(cfg, base, base / "config.yaml", [], "r", "closed", "S65", ["HumanEval_0"], [1],
                              ["M1"], True, None, "")
    assert e["anthropic"]["sdk_version"] == "2.3.0" and e["anthropic"]["api_version"]
    assert e["max_cost_usd"] == cfg.spending.experiment_max_cost_usd and e["model"] == cfg.models.closed.model


def test_estimate_from_pilot_adds_d31_output_for_cut_kill_calls(base):
    cfg = load_config(base / "config.yaml")
    p = base / "pilot"
    (p / "cells").mkdir(parents=True)
    ledger, calls = [], []
    for i, (purpose, stop, cap, usd) in enumerate([("initial_suite", "end_turn", 4096, 0.25),
                                                    ("kill_mutant", "max_tokens", 1024, 0.5)]):
        ledger += [{"event": "pending", "id": f"s{i}"},
                   {"event": "completed", "id": f"s{i}", "input_tokens": 900 * (i + 1), "output_tokens": 10, "cost_usd": usd}]
        calls.append({"cached": False, "purpose": purpose, "stop_reason": stop, "max_tokens": cap,
                      "input_tokens": 900 * (i + 1), "output_tokens": 10, "provider_meta": {"spend_id": f"s{i}"},
                      "context": {"call_seq": i + 1}})
    for m, cs in (("M1", calls[:1]), ("M2", calls[1:])):
        log = base / "logs" / m
        log.mkdir(parents=True)
        (log / "llm_calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cs))
        (p / "cells" / f"HumanEval_0__{m}.json").write_text(json.dumps({"cut_id": "HumanEval/0", "log_dir": f"logs/{m}"}))
    (p / "spend.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ledger))
    est = runner.estimate_from_pilot(cfg, base, p, n_task_seeds=10)
    assert est["mean_usd_per_task_seed"] == pytest.approx(0.75) and est["estimate_usd"] == pytest.approx(7.5)
    extra = cfg.generation.output_caps.kill - 1024
    assert est["d31_extra_output_tokens"] == extra and est["pilot_truncated_kill_calls"] == 1
    assert est["adjusted_usd_per_task_seed"] == pytest.approx(0.75 + extra * cfg.prices_usd_per_mtok.closed.output / 1e6)
    from mgtg.llm.spend import request_cost_usd
    max_cap = max(cfg.generation.output_caps.model_dump().values())
    assert est["upper_bound_usd"] == pytest.approx(
        10 * 2 * cfg.budget.B * request_cost_usd(cfg.prices_usd_per_mtok.closed, 1800, max_cap))
    text = runner.render_estimate(est, 1.0, 0.0, "m")
    assert "exceeds the remaining cap" in text


# ------------------------------------------------------------------------------------------ post-hoc

def _fake_mutmut(kills_by_test: dict[str, set[str]], mutants=("m1", "m2", "m3", "m4")):
    def run(stage, rels, timeout, mapping, max_children):
        killed = set().union(*(kills_by_test[Path(r).stem] for r in rels))
        ms = [Mutant(n, "killed" if n in killed else "survived", "killed" if n in killed else "survived", "")
              for n in mutants]
        return MutmutRun(status="ok", wall_clock_s=0.0, mutants=ms)
    return run


def _posthoc_cell(ws: Path) -> tuple[dict, list[dict]]:
    gen = ws / "gen" / "r" / "m2_open_s1"
    gen.mkdir(parents=True)
    for n in ("ta", "tb", "tc"):
        (gen / f"{n}.py").write_text("x = 1\n")
    recs = [{"seq": 1, "call_seq": 1, "final_name": "ta", "file": "gen/r/m2_open_s1/ta.py"},
            {"seq": 2, "call_seq": 2, "final_name": None},
            {"seq": 3, "call_seq": 2, "final_name": "tb", "file": "gen/r/m2_open_s1/tb.py"},   # repaired in call 3
            {"seq": 4, "call_seq": 4, "final_name": "tc", "file": "gen/r/m2_open_s1/tc.py"}]
    calls = [{"context": {"call_seq": i, "phase": "initial" if i == 1 else "targeting"}} for i in range(1, 5)]
    calls.append({"context": {"call_seq": 3, "test_seq": 3}})
    cell = {"method": "M2", "cut_id": "HumanEval/0", "workspace": ws.name, "cell": "m2_open_s1", "seed": 1,
            "provider": "fake", "model": "fake-1", "budget": {"B": 6, "calls_used": 4}, "test_records": recs,
            "final": {"ms": 0.75, "n_mutants": 4}, "log_dir": "logs/ph"}
    return cell, calls


def test_ms_curve_rebuilds_per_call_suites_and_carries_forward(base):
    cfg = load_config(base / "config.yaml")
    ws = base / "workspaces" / "humaneval" / "HumanEval_0"
    cell, calls = _posthoc_cell(ws)
    files = posthoc.suite_test_files(cell, ws, base / "nowhere")
    mm = _fake_mutmut({"ta": {"m1"}, "tb": {"m2"}, "tc": {"m3"}})
    res = posthoc.ms_curve(cell, calls, files, ws, cfg, mutmut=mm)
    assert res["ms_by_call"] == [0.25, 0.25, 0.5, 0.75, 0.75, 0.75]      # tb counts from its repair (call 3)
    assert res["auc"] == pytest.approx(sum(res["ms_by_call"]) / 6) and res["auc_used"] == pytest.approx(1.75 / 4)
    assert res["check"] == "ok" and res["n_distinct_suites"] == 3
    cell["final"]["ms"] = 1.0
    assert posthoc.ms_curve(cell, calls, files, ws, cfg, mutmut=mm)["check"] == "MISMATCH"


def test_format_repair_uses_its_own_budget_unit(base):
    """Call 2 needs a format repair (attempt 2, same call_seq), so calls 3 and 4 end at units 4 and 5."""
    ws = base / "workspaces" / "humaneval" / "HumanEval_0"
    cell, calls = _posthoc_cell(ws)
    calls.insert(2, {"attempt": 2, "context": {"call_seq": 2, "phase": "targeting"}})
    cell["budget"]["calls_used"] = 5
    states = posthoc.suite_states(cell, calls)
    assert [s["tests"] for s in states] == [("ta",), ("ta",), ("ta",), ("ta", "tb"), ("ta", "tb", "tc")]
    assert [s["phase"] for s in states] == ["initial"] + ["targeting"] * 4


def test_ms_curve_empty_first_suite_and_missing_file(base):
    cfg = load_config(base / "config.yaml")
    ws = base / "workspaces" / "humaneval" / "HumanEval_0"
    cell, calls = _posthoc_cell(ws)
    cell["test_records"][0]["final_name"] = None              # nothing kept after call 1
    files = posthoc.suite_test_files(cell, ws, base / "nowhere")
    res = posthoc.ms_curve(cell, calls, files, ws, cfg, mutmut=_fake_mutmut({"tb": {"m2"}, "tc": {"m3"}}))
    assert res["ms_by_call"][:3] == [0.0, 0.0, 0.25] and res["curve"][0]["mutmut_status"] == "empty"
    (ws / "gen" / "r" / "m2_open_s1" / "tc.py").unlink()
    with pytest.raises(FileNotFoundError):
        posthoc.suite_test_files(cell, ws, base / "nowhere")


def test_posthoc_run_writes_files_skips_done_and_main(base, monkeypatch):
    cfg = load_config(base / "config.yaml")
    ws = base / "workspaces" / "humaneval" / "HumanEval_0"
    cell, calls = _posthoc_cell(ws)
    out = base / "results" / "experiment" / "ph"
    (out / "cells").mkdir(parents=True)
    (out / "cells" / "HumanEval_0__M2__open__s1.json").write_text(json.dumps(cell))
    (base / "logs" / "ph").mkdir(parents=True)
    (base / "logs" / "ph" / "llm_calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    mm = _fake_mutmut({"ta": {"m1"}, "tb": {"m2"}, "tc": {"m3"}})
    rows = posthoc.run(cfg, base, out, mutmut=mm, log=lambda s: None)
    assert len(rows) == 1 and rows[0]["check"] == "ok" and (out / "posthoc" / "HumanEval_0__M2__open__s1.json").exists()
    boom = _fake_mutmut({})                                    # would raise KeyError if called again
    assert posthoc.run(cfg, base, out, mutmut=boom, log=lambda s: None)[0]["auc"] == rows[0]["auc"]
    monkeypatch.setattr(posthoc, "run", lambda *a, **k: rows)
    assert posthoc.main(["--config", str(base / "config.yaml"), "--run-name", "ph"]) == 0
    assert posthoc.main(["--config", str(base / "config.yaml"), "--run-name", "none"]) == 1


def test_final_check_reports_mismatch_outcome_changes_and_missing_result():
    mapping = {"killed": "killed", "timeout": "killed", "survived": "survived"}
    cell = {"final": {"ms": 0.5, "mutant_status": {"a": "killed", "b": "survived"}}}

    def scored(a, b, ms):
        return {"mutmut_status": "ok", "ms": ms, "mutant_status": {"a": a, "b": b}}

    same = posthoc.final_check(cell, scored("timeout", "survived", 0.5), mapping)      # timeout counts as killed (D7)
    assert same["check"] == "ok" and same["n_outcome_changes"] == 0
    swapped = posthoc.final_check(cell, scored("survived", "killed", 0.5), mapping)
    assert swapped["check"] == "ok" and [c["mutant"] for c in swapped["outcome_changes"]] == ["a", "b"]
    diff = posthoc.final_check(cell, scored("killed", "killed", 1.0), mapping)
    assert diff["check"] == "MISMATCH" and diff["outcome_changes"][0]["mutant"] == "b"
    none = posthoc.final_check(cell, {"mutmut_status": "timeout", "ms": None}, mapping)
    assert none["check"] == "NOT_EVALUATED" and none["n_outcome_changes"] == 0


def test_posthoc_covers_m0_excludes_cuts_and_lists_mismatches(base, capsys, monkeypatch):
    out = base / "results" / "experiment" / "ph"
    (out / "cells").mkdir(parents=True)
    cfg = load_config(base / "config.yaml")
    ws = base / "workspaces" / "humaneval" / "HumanEval_0"
    final = pilot.run_m0_cell(ws, cfg)[0]["final"]
    cell = {"method": "M0", "cut_id": "HumanEval/0", "workspace": ws.name, "cell": "m0", "final": final}
    path = out / "cells" / "HumanEval_0__M0.json"
    path.write_text(json.dumps(cell))
    (out / "cells" / "HumanEval_9__M0.json").write_text(json.dumps({**cell, "workspace": "HumanEval_9"}))  # no workspace
    before = path.read_text()
    argv = ["--config", str(base / "config.yaml"), "--run-name", "ph", "--exclude-cuts"]
    assert posthoc.main([*argv, "HumanEval/9", "--mutmut-max-children", "2"]) == 0
    text = capsys.readouterr().out
    assert "HumanEval_0__M0: ok" in text and "MISMATCH list (0):\n  none" in text and "HumanEval_9__" not in text
    saved = json.loads((out / "posthoc" / "HumanEval_0__M0.json").read_text())
    assert saved["final_reeval"]["mutant_status"] == final["mutant_status"] and saved["max_children"] == 2
    assert not (out / "posthoc" / "HumanEval_9__M0.json").exists()
    assert path.read_text() == before                                                  # cell files never change

    path.write_text(json.dumps({**cell, "final": {**final, "ms": final["ms"] / 2}}))
    assert posthoc.main([*argv, "9", "--force"]) == 0
    assert "MISMATCH list (1):\n  HumanEval_0__M0: MISMATCH stored=" in capsys.readouterr().out
    monkeypatch.setattr(posthoc, "run", lambda *a, **k: pytest.fail("must not run"))
    assert posthoc.main([*argv, "HumanEval_77"]) == 1                                  # a typo is refused


def test_evaluate_suite_runs_real_mutmut_on_copied_files(base):
    cfg = load_config(base / "config.yaml")
    ws = base / "workspaces" / "humaneval" / "HumanEval_0"
    res = posthoc.evaluate_suite(ws, [ws / "tests_m0" / "test_ref.py"], cfg)
    assert res["mutmut_status"] == "ok" and 0 < res["n_killed"] < res["n_mutants"]
