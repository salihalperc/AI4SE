"""Generators M1/M2 with a scripted fake LLM on a tiny real workspace (real sandbox, real mutmut).

The fake decides what to answer from the prompt kind, so the tests check behaviour (budget accounting,
repair, D3 keep rule, survivor targeting, empty-suite handling) rather than fixed numbers.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mgtg.config import load_config
from mgtg.generators import common
from mgtg.generators.common import (BudgetExhausted, CallBudget, GenContext, GenSettings, call_seed, rename_test,
                                    unique_name)
from mgtg.generators.m1_baseline import run_m1
from mgtg.generators.m2_mutation_guided import pick_survivors, run_m2, survivor_rng
from mgtg.llm.base import Completion, LLMClient, LLMTimeout, ResponseCache, RunLogger
from mgtg.validate.ast_filter import FilterPolicy

CFG = load_config(Path(__file__).resolve().parents[1] / "config.yaml")
POLICY = FilterPolicy.from_config(CFG.validation)
SOLUTION = ('def add_if_pos(a, b):\n    """Return a + b if a is positive, else b."""\n'
            "    if a > 0:\n        return a + b\n    return b\n")


def t(name: str, body: str) -> dict:
    return {"test_name": name, "test_code": f"from solution import add_if_pos\n\ndef {name}():\n{body}",
            "target_behavior": "x"}


GOOD = t("test_basic", "    assert add_if_pos(2, 3) == 5\n")
WRONG = t("test_wrong", "    assert add_if_pos(2, 3) == 6\n")
FIXED = t("test_wrong", "    assert add_if_pos(-2, 3) == 3\n")
KILLER = t("test_boundary_one", "    assert add_if_pos(1, 3) == 4\n")  # kills `a > 1`


def kind_of(messages: list[dict]) -> str:
    last = messages[-1]["content"]
    if "could not be used because" in last:
        return "format_repair"
    if last.startswith("Your test `"):
        return "repair"
    if "<mutant_diff>" in last:
        return "kill"
    if "already has the tests" in last:
        return "more"
    return "initial"


class ScriptedLLM(LLMClient):
    """Answers by prompt kind. `script[kind]` is a list of replies (str, dict, or an Exception to raise)."""
    provider = "fake"

    def __init__(self, script: dict[str, list], **kw):
        super().__init__(model="fake-1", temperature=None, **kw)
        self.script = {k: list(v) for k, v in script.items()}
        self.requests: list[tuple[str, list[dict]]] = []
        self.seeds: list[int | None] = []

    def _complete(self, messages, schema, seed):
        kind = kind_of(messages)
        self.requests.append((kind, messages))
        self.seeds.append(seed)
        queue = self.script.get(kind) or self.script.get("*")
        if not queue:
            raise AssertionError(f"no scripted reply left for {kind}")
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return Completion(text=text, input_tokens=100, output_tokens=50, latency_s=0.5, model="fake-1")


@pytest.fixture
def ws(tmp_path) -> Path:
    w = tmp_path / "ws"
    (w / "tests_m0").mkdir(parents=True)
    (w / "solution.py").write_text(SOLUTION)
    (w / "tests_m0" / "test_ref.py").write_text("from solution import add_if_pos\n\ndef test_ref():\n"
                                                 "    assert add_if_pos(2, 3) == 5\n")
    return w


def make_ctx(ws, client, B=6, label="m_fake_s1", run_id="run1", **over) -> GenContext:
    settings = GenSettings.from_config(CFG, seed=1, B=B)
    if over:
        settings = GenSettings(**{**settings.__dict__, **over})
    logger = RunLogger(ws.parent / "logs" / label)
    client.logger = logger
    return GenContext(workspace=ws, cut_id="T/0", entry_point="add_if_pos", client=client, policy=POLICY,
                      settings=settings, logger=logger, label=label, run_id=run_id)


def suite(*tests) -> dict:
    return {"tests": list(tests)}


def kill(test: dict) -> dict:
    return {"analysis": "a = 1 separates `a > 0` from `a > 1`", "test": test}


# ---------------------------------------------------------------------------------------------- budget

def test_call_budget_refuses_to_exceed_limit():
    b = CallBudget(2)
    b.charge(2)
    assert b.remaining == 0
    with pytest.raises(BudgetExhausted):
        b.charge(1)


def test_m1_spends_exactly_B_and_repair_calls_count(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD, WRONG)], "repair": [FIXED],
                       "more": [suite(t("test_more", "    assert add_if_pos(0, 4) == 4\n"))]})
    ctx = make_ctx(ws, llm, B=4)
    s = run_m1(ctx)
    assert s["budget"]["calls_used"] == 4 == s["llm"]["calls"] == len(llm.requests)
    kinds = [k for k, _ in llm.requests]
    assert kinds[:2] == ["initial", "repair"] and kinds.count("more") == 2
    wrong = next(r for r in s["test_records"] if r["attempts"][0]["test_name"] == "test_wrong")
    assert wrong["status"] == "accepted" and wrong["n_repairs"] == 1
    assert wrong["first_attempt_valid"] is False and wrong["final_valid"] is True
    assert s["tests"]["valid_after_repair"] == 1
    # the second "more" answer reuses the name test_more -> renamed, not rejected
    assert s["tests"]["renamed"] == 1
    files = sorted(p.name for p in (ws / "gen" / "run1" / "m_fake_s1").glob("*.py"))
    assert files == sorted(Path(f).name for f in s["suite_files"]) and len(files) == 4
    assert s["final"]["mutmut_status"] == "ok" and s["final"]["n_mutants"] > 0


def test_m1_never_shows_mutants_to_the_model(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "more": [suite(GOOD)]})
    run_m1(make_ctx(ws, llm, B=3))
    assert all("mutant" not in m["content"].lower() for _, msgs in llm.requests for m in msgs)


def test_rejected_test_is_dropped_with_reason_after_r_repairs(ws):
    bad = t("test_bad", "    import os\n    assert add_if_pos(1, 1) == 2\n")
    llm = ScriptedLLM({"initial": [suite(bad)], "repair": [bad], "more": [suite(GOOD)]})
    s = run_m1(make_ctx(ws, llm, B=3))
    rec = s["test_records"][0]
    assert rec["status"] == "rejected" and rec["n_repairs"] == CFG.budget.r
    assert rec["final_reason"].startswith("rejected_static") and "[import]" in rec["final_reason"]
    assert not (ws / "gen" / "run1" / "m_fake_s1" / "test_bad.py").exists()
    assert s["tests"]["reject_reasons"] == {"rejected_static": 1}


def test_format_repair_is_not_allowed_past_the_budget(ws):
    llm = ScriptedLLM({"initial": ["not json"]})
    s = run_m1(make_ctx(ws, llm, B=1))
    assert len(llm.requests) == 1 and s["budget"]["calls_used"] == 1
    assert s["test_records"][0]["final_reason"].startswith("no_parse")


def test_no_repair_when_budget_is_used_up(ws):
    llm = ScriptedLLM({"initial": [suite(WRONG)]})
    s = run_m1(make_ctx(ws, llm, B=1))
    assert s["test_records"][0]["n_repairs"] == 0 and len(llm.requests) == 1


# -------------------------------------------------------------------------------------------------- M2

def test_m2_targets_survivors_and_kills_one(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(KILLER)], "repair": [KILLER]})
    ctx = make_ctx(ws, llm, B=8)
    s = run_m2(ctx)
    assert s["rounds"][0]["n_survivors"] > 0
    kills = [r for r in s["test_records"] if r["origin"] == "kill"]
    assert kills and all(r["target_mutant"] for r in kills)
    assert any(r["status"] == "accepted" and r["final_kills_target"] for r in kills)
    assert all(n <= CFG.generation.max_targets_per_mutant for n in s["targeted"].values())
    assert s["budget"]["calls_used"] <= 8
    m1_like = s["rounds"][0]["n_survivors"] / s["rounds"][0]["n_mutants"]
    assert 1 - s["final"]["ms"] < m1_like          # fewer survivors than after the initial suite
    kill_prompt = next(m for k, m in llm.requests if k == "kill")[-1]["content"]
    assert "<mutant_diff>" in kill_prompt and "test_basic" in kill_prompt


def test_m2_keeps_test_that_misses_its_target_d3(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(t("test_same", "    assert add_if_pos(2, 3) == 5\n"))],
                       "repair": [t("test_same", "    assert add_if_pos(2, 3) == 5\n")]})
    s = run_m2(make_ctx(ws, llm, B=4))
    missed = [r for r in s["test_records"] if r["status"] == "accepted_missed_target"]
    assert missed and all(r["final_valid"] and r["final_kills_target"] is False for r in missed)
    assert all(Path(ws / r["file"]).exists() for r in missed)


def test_m2_stops_when_every_survivor_was_targeted(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "*": [kill(t("test_same", "    assert add_if_pos(2, 3) == 5\n"))]})
    s = run_m2(make_ctx(ws, llm, B=50, r=0))
    assert s["stop_reason"] in ("all_survivors_targeted", "no_survivors")
    assert s["budget"]["calls_used"] < 50


def test_m2_with_empty_initial_suite_uses_all_mutants(ws):
    llm = ScriptedLLM({"initial": [suite(WRONG)], "repair": [WRONG], "kill": [kill(KILLER)]})
    s = run_m2(make_ctx(ws, llm, B=4))
    first = s["rounds"][0]
    assert first["n_tests"] == 0 and first["n_survivors"] == first["n_mutants"] > 0


def test_m2_initial_phase_matches_m1_requests(ws):
    a = ScriptedLLM({"initial": [suite(GOOD)], "more": [suite(GOOD)]})
    b = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(KILLER)]})
    run_m1(make_ctx(ws, a, B=1, label="m1_x"))
    run_m2(make_ctx(ws, b, B=2, label="m2_x"))
    assert a.requests[0][1] == b.requests[0][1]


def test_pick_survivors_is_seeded_and_respects_limits():
    surv = [f"m{i}" for i in range(10)]
    p1 = pick_survivors(surv, {}, 1, 2, survivor_rng(1, "T/0"))
    p2 = pick_survivors(list(reversed(surv)), {}, 1, 2, survivor_rng(1, "T/0"))
    assert p1 == p2 and len(p1) == 2
    assert pick_survivors(surv, {m: 1 for m in surv}, 1, 2, survivor_rng(1, "T/0")) == []
    assert pick_survivors(["a"], {}, 1, 5, survivor_rng(1, "x")) == ["a"]


# --------------------------------------------------------------------------------------------- helpers

def test_rename_test_and_unique_name():
    code, ok = rename_test(GOOD["test_code"], "test_basic", "test_basic_2")
    assert ok and "def test_basic_2()" in code
    assert rename_test("def (:", "a", "b") == ("def (:", False)
    assert unique_name("test_a", {"test_a", "test_a_2"}) == "test_a_3"


def test_timeout_counts_as_one_call_without_format_repair(tmp_path):
    llm = ScriptedLLM({"*": [LLMTimeout("too slow")]}, logger=RunLogger(tmp_path))
    from mgtg.llm.dto import TestSuiteResponse
    res = llm.generate([{"role": "user", "content": "x"}], TestSuiteResponse)
    assert res.parsed is None and res.n_calls == 1 and res.error == "request timed out"
    assert res.usage.tokens_unknown
    line = json.loads((tmp_path / "llm_calls.jsonl").read_text().splitlines()[0])
    assert line["stop_reason"] == "timeout"


def test_truncated_answer_is_shortened_in_format_repair(tmp_path):
    class Trunc(ScriptedLLM):
        def _complete(self, messages, schema, seed):
            self.requests.append(("x", messages))
            if len(self.requests) == 1:
                return Completion(text='{"tests": [' + "x" * 5000, input_tokens=1, output_tokens=2048,
                                  latency_s=1.0, model="f", stop_reason="length")
            return Completion(text=json.dumps(suite(GOOD)), input_tokens=1, output_tokens=1, latency_s=1.0, model="f")

    from mgtg.llm.dto import TestSuiteResponse
    llm = Trunc({})
    res = llm.generate([{"role": "user", "content": "x"}], TestSuiteResponse)
    assert res.parsed is not None and res.n_calls == 2
    echo = llm.requests[1][1][-2]["content"]
    assert echo.endswith("[truncated]") and len(echo) < 2000
    assert "cut off at the output token limit" in llm.requests[1][1][-1]["content"]


def test_all_survive_marks_reference_mutants_no_tests(ws):
    from mgtg.mutation.runner import run_mutmut
    ref = run_mutmut(ws, ["tests_m0"], 120, CFG.mutation.status_mapping)
    run = common.all_survive(ref, dict(CFG.mutation.status_mapping))
    assert len(run.mutants) == len(ref.mutants) and all(m.outcome == "survived" for m in run.mutants)
    assert common.score_run(run, dict(CFG.mutation.status_mapping))["ms"] == 0


def test_each_call_gets_its_own_reproducible_seed(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "more": [suite(GOOD)]})
    run_m1(make_ctx(ws, llm, B=3))
    assert llm.seeds == [call_seed(1, i) for i in (1, 2, 3)] and len(set(llm.seeds)) == 3
    assert call_seed(2, 1) != call_seed(1, 1)
    with pytest.raises(ValueError):
        call_seed(1, 1000)


# ----------------------------------------------------------------------------- cache hits and timing

def test_cache_hits_count_at_their_logged_latency_and_as_calls(ws, tmp_path):
    """M2's first call is replayed from M1's cache entry: no live time, but full latency and one call of B."""
    cache = ResponseCache(tmp_path / "cache")
    m1 = ScriptedLLM({"initial": [suite(GOOD)]}, cache=cache)
    s1 = run_m1(make_ctx(ws, m1, B=1, label="m1_x"))
    m2 = ScriptedLLM({"kill": [kill(KILLER)], "repair": [KILLER]}, cache=cache)   # no "initial" reply: must hit
    s2 = run_m2(make_ctx(ws, m2, B=3, label="m2_x"))

    assert s1["llm"]["cached_calls"] == 0 and s1["llm"]["cached_latency_s"] == 0
    assert s1["timing"]["uncached_equivalent_s"] == s1["timing"]["wall_clock_s"]

    logged = [json.loads(l) for l in (ws.parent / "logs" / "m2_x" / "llm_calls.jsonl").read_text().splitlines()]
    hits = [l for l in logged if l["cached"]]
    live = [l for l in logged if not l["cached"]]
    assert len(hits) == s2["llm"]["cached_calls"] == 1 and len(live) == len(m2.requests) > 0
    assert s2["llm"]["cached_latency_s"] == pytest.approx(sum(l["latency_s"] for l in hits))
    assert s2["llm"]["cached_latency_s"] > 0
    assert s2["llm"]["live_latency_s"] == pytest.approx(sum(l["latency_s"] for l in live))
    assert s2["llm"]["model_latency_s"] == pytest.approx(s2["llm"]["live_latency_s"] + s2["llm"]["cached_latency_s"])
    assert s2["timing"]["uncached_equivalent_s"] == pytest.approx(
        s2["timing"]["wall_clock_s"] + s2["llm"]["cached_latency_s"], abs=0.002)
    # the hit is charged to the budget like any other call
    assert s2["budget"]["calls_used"] == s2["llm"]["calls"] == len(logged)


# --------------------------------------------------------------------------------- suite dir isolation

def test_two_runs_on_the_same_task_keep_separate_suites(ws):
    other = t("test_other", "    assert add_if_pos(0, 4) == 4\n")
    s1 = run_m1(make_ctx(ws, ScriptedLLM({"initial": [suite(GOOD)]}), B=1, run_id="run1"))
    before = {f: (ws / f).read_text() for f in s1["suite_files"]}
    s2 = run_m1(make_ctx(ws, ScriptedLLM({"initial": [suite(other)]}), B=1, run_id="run2"))
    assert before and s1["cell"] == s2["cell"] and s1["suite_dir"] != s2["suite_dir"]
    assert {f: (ws / f).read_text() for f in s1["suite_files"]} == before
    assert [Path(f).name for f in s2["suite_files"]] == ["test_other.py"]


def test_existing_suite_dir_is_never_overwritten(ws):
    s1 = run_m1(make_ctx(ws, ScriptedLLM({"initial": [suite(GOOD)]}), B=1))
    llm = ScriptedLLM({"initial": [suite(GOOD)]})
    with pytest.raises(FileExistsError):
        run_m1(make_ctx(ws, llm, B=1))
    assert llm.requests == []                       # refused before any call was spent
    assert all((ws / f).exists() for f in s1["suite_files"])


@pytest.mark.parametrize("bad", ["", "..", "a/b", "/abs"])
def test_run_id_must_be_a_plain_directory_name(ws, bad):
    with pytest.raises(ValueError):
        make_ctx(ws, ScriptedLLM({}), run_id=bad)


def test_pilot_runs_with_different_out_do_not_share_suites(tmp_path, monkeypatch):
    from mgtg.generators import pilot
    ws = tmp_path / CFG.paths.workspaces / "humaneval" / "HumanEval_0"
    (ws / "tests_m0").mkdir(parents=True)
    (ws / "solution.py").write_text(SOLUTION)
    (ws / "tests_m0" / "test_ref.py").write_text("from solution import add_if_pos\n\ndef test_ref():\n"
                                                  "    assert add_if_pos(2, 3) == 5\n")
    (ws / "meta.json").write_text(json.dumps({"task_id": "HumanEval/0", "entry_point": "add_if_pos"}))

    def fake_client(cfg, which, logger, base, use_cache=True):
        assert which == "open"
        return ScriptedLLM({"initial": [suite(GOOD)], "more": [suite(GOOD)], "*": [kill(KILLER)],
                            "repair": [KILLER]}, logger=logger)

    monkeypatch.setattr(pilot, "make_client", fake_client)
    cells = []
    for out in (tmp_path / "out_a", tmp_path / "out_b"):
        pilot.run_pilot(CFG, tmp_path, out, {"chosen": ["HumanEval_0"]}, 1, 2, use_cache=False, log=lambda s: None)
        cells.append(pilot.load_cells(out)["HumanEval_0"])
    for m in ("M1", "M2"):
        a, b = cells[0][m], cells[1][m]
        assert a["suite_dir"] != b["suite_dir"] and a["run_id"] != b["run_id"]
        for cell, out in ((a, "out_a"), (b, "out_b")):
            assert cell["suite_files"] and all((ws / f).exists() for f in cell["suite_files"])
            copied = tmp_path / out / "suites" / "HumanEval_0" / cell["cell"]
            assert sorted(p.name for p in copied.glob("*.py")) == sorted(Path(f).name for f in cell["suite_files"])

    # both times appear in the rows and table built from the saved cells
    sel = {"rule": "r", "select_seed": 1, "n_candidates": 1}
    rows = pilot.table_rows({"HumanEval_0": cells[0]}, ["HumanEval_0"])
    assert rows[0]["M2_wall_s"] == cells[0]["M2"]["timing"]["wall_clock_s"]
    assert rows[0]["M2_time_s"] == cells[0]["M2"]["timing"]["uncached_equivalent_s"]
    census = {"summary": {"n_cuts": 1, "mutmut_wall_clock_s_total": 1.0}}
    text = pilot.render_table(rows, pilot.projections({"HumanEval_0": cells[0]}, census, CFG), sel)
    assert "M2 time (wall)" in text
