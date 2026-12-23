"""Generators M1/M2 with a scripted fake LLM on a tiny real workspace (real sandbox, real mutmut).

The fake decides what to answer from the prompt kind, so the tests check behaviour (budget accounting,
repair, D3 keep rule, survivor targeting, empty-suite handling) rather than fixed numbers.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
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
MORE = t("test_more", "    assert add_if_pos(0, 4) == 4\n")
SAME = t("test_same", "    assert add_if_pos(2, 3) == 5\n")   # kills nothing the initial suite misses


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


@dataclass(frozen=True)
class Capped:
    """A scripted answer that stopped at the output cap (D24)."""
    text: str = '{"tests": [{"test_name": "test_x", "test_code": "assert f(1) == 1\\n    assert f(11) == 11'
    stop_reason: str = "length"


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
        if isinstance(reply, Capped):
            return Completion(text=reply.text, input_tokens=100, output_tokens=2048, latency_s=0.5, model="fake-1",
                              stop_reason=reply.stop_reason)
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
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(KILLER)], "repair": [KILLER], "more": [suite(MORE)]})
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


def test_m2_stops_targeting_when_every_survivor_was_targeted(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(SAME)], "more": [suite(MORE)]})
    s = run_m2(make_ctx(ws, llm, B=50, r=0))
    assert s["stop_reason"] == "all_survivors_targeted"
    assert s["targeting_end"]["calls_used"] < 50 and s["rounds"][-1]["picks"] == []
    assert all(n <= CFG.generation.max_targets_per_mutant for n in s["targeted"].values())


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


def _logged_calls(ws, label="m_fake_s1") -> list[dict]:
    path = ws.parent / "logs" / label / "llm_calls.jsonl"
    return [json.loads(l) for l in path.read_text().splitlines()]


@pytest.mark.parametrize("stop", ["length", "max_tokens"])
def test_d24_m1_truncated_call_counts_is_logged_and_m1_moves_on(ws, stop):
    llm = ScriptedLLM({"initial": [Capped(stop_reason=stop)], "more": [suite(GOOD)]})
    s = run_m1(make_ctx(ws, llm, B=3))
    kinds = [k for k, _ in llm.requests]
    assert kinds == ["initial", "more", "more"]                      # no format repair; next "more" call
    assert s["budget"]["calls_used"] == 3 == s["llm"]["calls"]       # the truncated call counted toward B
    assert s["llm"]["truncated_calls"] == 1
    rec = s["test_records"][0]
    assert rec["status"] == "rejected" and rec["attempts"][0]["status"] == "truncated"
    assert rec["final_reason"].startswith("truncated") and s["tests"]["reject_reasons"].get("truncated") == 1
    first = _logged_calls(ws)[0]
    assert first["truncated"] is True and first["stop_reason"] == stop and first["kind"] == "initial"
    assert any(r["status"] == "accepted" for r in s["test_records"])


def test_d39_m1_ollama_repeat_limit_abort_costs_one_call_and_m1_moves_on(ws):
    """The open_main crash: the abort hits a "more" call. Real OllamaClient, mocked HTTP."""
    from types import SimpleNamespace

    from mgtg.llm.ollama_client import OllamaClient

    def ok(test):
        data = {"model": "m", "message": {"content": json.dumps(suite(test))}, "done_reason": "stop",
                "prompt_eval_count": 10, "eval_count": 5}
        return SimpleNamespace(status_code=200, json=lambda: data, text="")

    body = '{"error":"prediction aborted, token repeat limit reached"}'
    replies = [ok(GOOD), SimpleNamespace(status_code=500, text=body), ok(MORE)]
    sent = []

    def post(url, json=None, timeout=None):
        if url.endswith("/api/show"):
            return SimpleNamespace(status_code=200, json=lambda: {"parameters": None})
        sent.append(json)
        return replies.pop(0)

    client = OllamaClient("m", None, session=SimpleNamespace(post=post), max_format_repairs=1)
    ctx = make_ctx(ws, client, B=3)
    client.logger = ctx.logger
    with pytest.warns(RuntimeWarning, match="token repeat limit reached"):
        s = run_m1(ctx)
    assert len(sent) == 3 == s["budget"]["calls_used"] == s["llm"]["calls"]
    calls = _logged_calls(ws)
    assert [c["kind"] for c in calls] == ["initial"] * 3             # no format repair
    assert [c["purpose"] for c in calls] == ["initial_suite", "more_suite", "more_suite"]   # and no test repair
    assert [c["truncated"] for c in calls] == [False, True, False]
    assert [c["seed"] for c in calls] == [1001, 1002, 1003]          # seeds of later calls do not shift
    assert s["llm"]["truncated_calls"] == 1
    aborted = [r for r in s["test_records"] if r["call_seq"] == 2]
    assert [a["status"] for r in aborted for a in r["attempts"]] == ["truncated"]


def test_d24_m2_truncated_kill_call_moves_on_to_the_next_target(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [Capped(), kill(KILLER)], "more": [suite(MORE)]})
    s = run_m2(make_ctx(ws, llm, B=8, r=0))
    kinds = [k for k, _ in llm.requests]
    assert "format_repair" not in kinds and kinds[:3] == ["initial", "kill", "kill"]
    kills = [r for r in s["test_records"] if r["origin"] == "kill"]
    assert kills[0]["attempts"][0]["status"] == "truncated" and kills[0]["status"] == "rejected"
    assert kills[1]["target_mutant"] != kills[0]["target_mutant"]   # next target, not a retry
    assert s["llm"]["truncated_calls"] == 1 and s["budget"]["calls_used"] == len(llm.requests)
    assert sum(1 for c in _logged_calls(ws) if c["truncated"]) == 1


def test_d24_truncated_repair_answer_is_not_format_repaired(ws):
    llm = ScriptedLLM({"initial": [suite(WRONG)], "repair": [Capped()], "more": [suite(GOOD)]})
    s = run_m1(make_ctx(ws, llm, B=3))
    kinds = [k for k, _ in llm.requests]
    assert kinds == ["initial", "repair", "more"]
    rec = s["test_records"][0]
    assert [a["status"] for a in rec["attempts"]] == ["original_failed", "truncated"]
    assert rec["status"] == "rejected" and s["llm"]["truncated_calls"] == 1


REFUSED = Capped(text='{"tests": [', stop_reason="refusal")   # D32: a refusal is handled like a cap hit


def test_d32_m1_refused_call_counts_is_logged_and_m1_moves_on(ws):
    llm = ScriptedLLM({"initial": [REFUSED], "more": [suite(GOOD)]})
    s = run_m1(make_ctx(ws, llm, B=3))
    assert [k for k, _ in llm.requests] == ["initial", "more", "more"]   # no format repair
    assert s["budget"]["calls_used"] == 3 and s["llm"]["refused_calls"] == 1 and s["llm"]["truncated_calls"] == 0
    rec = s["test_records"][0]
    assert rec["attempts"][0]["status"] == "refused" and s["tests"]["reject_reasons"].get("refused") == 1
    assert _logged_calls(ws)[0]["refused"] is True


def test_d32_m2_refused_kill_call_moves_on_and_refused_repair_is_not_format_repaired(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [REFUSED, kill(KILLER)], "more": [suite(MORE)]})
    s = run_m2(make_ctx(ws, llm, B=8, r=0))
    kinds = [k for k, _ in llm.requests]
    assert "format_repair" not in kinds and kinds[:3] == ["initial", "kill", "kill"]
    kills = [r for r in s["test_records"] if r["origin"] == "kill"]
    assert kills[0]["attempts"][0]["status"] == "refused" and kills[1]["target_mutant"] != kills[0]["target_mutant"]

    w2 = ws.parent / "ws2"
    import shutil
    shutil.copytree(ws, w2, ignore=shutil.ignore_patterns("gen"))
    llm = ScriptedLLM({"initial": [suite(WRONG)], "repair": [REFUSED], "more": [suite(GOOD)]})
    s = run_m1(make_ctx(w2, llm, B=3, label="m_fake_s2"))
    assert [k for k, _ in llm.requests] == ["initial", "repair", "more"]
    assert [a["status"] for a in s["test_records"][0]["attempts"]] == ["original_failed", "refused"]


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
    te = cells[0]["M2"]["targeting_end"]
    assert rows[0]["ms_M2_targeting_end_text"].startswith(f"{te['n_killed']}/{te['n_mutants']}")
    assert rows[0]["M2_fallback_calls"] == cells[0]["M2"]["fallback_calls"]
    assert "MS M2 at end of targeting" in text and "M2 fallback calls" in text
    # a cell saved before D27 (no targeting_end / fallback_calls) still renders
    old = {m: {k: v for k, v in c.items() if k not in ("targeting_end", "fallback_calls")} for m, c in cells[0].items()}
    old_row = pilot.table_rows({"HumanEval_0": old}, ["HumanEval_0"])[0]
    assert old_row["ms_M2_targeting_end_text"] == "-" and old_row["M2_fallback_calls"] == "-"


def _proj_cell(provider: str, model: str, tin: int, tout: int) -> dict:
    return {"provider": provider, "model": model,
            "llm": {"calls": 3, "model_latency_s": 6.0, "cached_latency_s": 0.0, "input_tokens": tin,
                    "output_tokens": tout},
            "timing": {"wall_clock_s": 10.0, "uncached_equivalent_s": 12.0, "mutmut_s": 1.0, "validation_s": 2.0}}


@pytest.mark.parametrize("which, token_source, label", [("open", "proxy", "cost proxy M1"),
                                                         ("closed", "measured", "cost M1")])
def test_projection_label_names_where_closed_model_tokens_come_from(which, token_source, label):
    from mgtg.generators import pilot
    m = getattr(CFG.models, which)
    cells = {"HumanEval_0": {k: _proj_cell(m.provider, m.model, 1_000_000, 200_000) for k in ("M1", "M2")}}
    census = {"summary": {"n_cuts": 2, "mutmut_wall_clock_s_total": 1.0}}
    proj = pilot.projections(cells, census, CFG)
    cc = proj["closed_model"]
    assert cc["token_source"] == token_source
    price = CFG.prices_usd_per_mtok.closed
    cells_per_method = 2 * len(CFG.generation.seeds)
    assert cc["usd"]["M1"] == pytest.approx(cells_per_method * (1.0 * price.input + 0.2 * price.output))
    text = pilot.render_table([], proj, {"rule": "r", "select_seed": 1, "n_candidates": 1})
    closed_line = next(l for l in text.splitlines() if l.startswith("Projection, closed model"))
    assert label in closed_line
    assert ("proxy" in closed_line) == (which == "open")
    if which == "closed":
        assert m.model in closed_line and "measured" in closed_line
    # cells from both providers are flagged, not labelled as either
    mixed = {"HumanEval_0": {"M1": _proj_cell(CFG.models.open.provider, CFG.models.open.model, 1, 1),
                             "M2": _proj_cell(CFG.models.closed.provider, CFG.models.closed.model, 1, 1)}}
    assert pilot.projections(mixed, census, CFG)["closed_model"]["token_source"] == "mixed"


# ------------------------------------------------------------------------- interruption and resume (pilot)

OTHER = t("test_other", "    assert add_if_pos(0, 4) == 4\n")


class InterruptingLLM(ScriptedLLM):
    """Raises KeyboardInterrupt instead of answering live request number `stop_after` + 1."""
    stop_after: int | None = None

    def _complete(self, messages, schema, seed):
        if self.stop_after is not None and len(self.requests) >= self.stop_after:
            raise KeyboardInterrupt
        return super()._complete(messages, schema, seed)


class PilotHarness:
    """Runs `pilot.main` with the same command line; only the LLM client is fake (with a real cache)."""

    def __init__(self, root: Path, monkeypatch):
        from mgtg.generators import pilot
        self.pilot, self.root, self.mp = pilot, root, monkeypatch
        self.ws = root / CFG.paths.workspaces / "humaneval" / "HumanEval_0"
        (self.ws / "tests_m0").mkdir(parents=True)
        (self.ws / "solution.py").write_text(SOLUTION)
        (self.ws / "tests_m0" / "test_ref.py").write_text("from solution import add_if_pos\n\ndef test_ref():\n"
                                                           "    assert add_if_pos(2, 3) == 5\n")
        (self.ws / "meta.json").write_text(json.dumps({"task_id": "HumanEval/0", "entry_point": "add_if_pos"}))
        (root / "config.yaml").write_text((Path(__file__).resolve().parents[1] / "config.yaml").read_text())
        (root / CFG.paths.results).mkdir()
        (root / CFG.paths.results / "m2_census.json").write_text(
            json.dumps({"summary": {"n_cuts": 1, "mutmut_wall_clock_s_total": 1.0}}))
        self.out = root / CFG.paths.results / "small"
        self.argv = ["--config", str(root / "config.yaml"), "--tasks", "HumanEval/0", "--B", "4",
                     "--out", str(self.out)]
        monkeypatch.setattr(pilot, "_ollama_version", lambda url: None)

    def start(self, stop_method=None, stop_after=None) -> dict[str, InterruptingLLM]:
        clients: list[InterruptingLLM] = []

        def fake_client(cfg, which, logger, base, use_cache=True):
            assert which == "open"
            # initial: one good test + one wrong test (so a repair prompt must replay too)
            c = InterruptingLLM({"initial": [suite(GOOD, WRONG)], "repair": [FIXED], "more": [suite(OTHER)],
                                 "kill": [kill(KILLER)]}, logger=logger,
                                cache=ResponseCache(base / cfg.paths.cache / which))
            c.method = logger.run_dir.name.rsplit("__", 1)[1]
            if c.method == stop_method:
                c.stop_after = stop_after
            clients.append(c)
            return c

        self.mp.setattr(self.pilot, "make_client", fake_client)
        try:
            self.pilot.main(self.argv)
        finally:
            self.clients = {c.method: c for c in clients}
        return self.clients

    def cells(self):
        return self.pilot.load_cells(self.out).get("HumanEval_0", {})

    def run_ids(self):
        return [r["run_id"] for r in json.loads((self.out / "manifest.json").read_text())["runs"]]

    def log_lines(self, run_id, method):
        p = self.root / CFG.paths.results / "runs" / run_id / f"HumanEval_0__{method}" / "llm_calls.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()]


# M1 spends 4 calls (initial, repair, 2 x more). M2 replays initial + repair from M1's cache, so its first
# live call is a kill call: stop_after=0 interrupts it there.
@pytest.mark.parametrize("method,stop_after,label", [("M1", 2, "m1_open_s1"), ("M2", 0, "m2_open_s1")])
def test_interrupted_cell_restarts_cleanly_with_the_same_command(tmp_path, monkeypatch, method, stop_after, label):
    h = PilotHarness(tmp_path / "a", monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        h.start(method, stop_after)
    assert method not in h.cells()                       # no cell file for the unfinished cell
    finished = {m: (h.out / "cells" / f"HumanEval_0__{m}.json").read_bytes() for m in h.cells()}
    assert "M0" in finished
    [run1] = h.run_ids()
    partial = h.ws / "gen" / run1 / label
    partial_files = {p.name: p.read_text() for p in partial.glob("*.py")}
    assert partial_files                                  # interrupted after tests were already written
    (partial / "test_stale.py").write_text("def test_stale():\n    assert False\n")   # must not leak
    first_log = h.log_lines(run1, method)

    clients = h.start()
    run1b, run2 = h.run_ids()
    assert run1b == run1 != run2
    # finished cells untouched
    assert {m: (h.out / "cells" / f"HumanEval_0__{m}.json").read_bytes() for m in finished} == finished
    assert all(m not in clients for m in finished)
    # partial dir moved aside, nothing lost, nothing mixed into the new suite
    assert not partial.exists()
    aside = h.ws / "gen" / "_interrupted" / run1 / label
    assert {p.name for p in aside.glob("*.py")} == set(partial_files) | {"test_stale.py"}
    cell = h.cells()[method]
    assert cell["run_id"] == run2 and cell["suite_dir"] == f"gen/{run2}/{label}"
    for d in (h.ws / cell["suite_dir"], h.out / "suites" / "HumanEval_0" / label):
        assert sorted(p.name for p in d.glob("*.py")) == sorted(Path(f).name for f in cell["suite_files"])
        assert not (d / "test_stale.py").exists()
    # every call answered before the interruption is replayed, in order; only the rest is live
    second_log = h.log_lines(run2, method)
    n = len(first_log)
    assert n > 0 and all(l["cached"] for l in second_log[:n])
    assert [l["messages"] for l in second_log[:n]] == [l["messages"] for l in first_log]
    assert [l["raw_output"] for l in second_log[:n]] == [l["raw_output"] for l in first_log]
    assert cell["llm"]["cached_calls"] == n and len(clients[method].requests) == len(second_log) - n > 0
    assert cell["budget"]["calls_used"] == len(second_log) <= 4
    # traceability: first log unchanged; cell and attempts.jsonl name both starts
    assert h.log_lines(run1, method) == first_log
    assert [a["run_id"] for a in cell["interrupted_attempts"]] == [run1]
    assert (h.root / cell["interrupted_attempts"][0]["log_dir"] / "llm_calls.jsonl").exists()
    assert (h.root / cell["log_dir"] / "llm_calls.jsonl").exists()
    events = [json.loads(l) for l in (h.out / "attempts.jsonl").read_text().splitlines()]
    assert [(e["event"], e["run_id"]) for e in events if e["cell_key"] == f"HumanEval_0__{method}"] == [
        ("started", run1), ("started", run2), ("finished", run2)]

    # same suite, budget and score as a run that was never interrupted
    control = PilotHarness(tmp_path / "b", monkeypatch)
    control.start()
    ref = control.cells()[method]
    read = lambda ws, c: {Path(f).name: (ws / f).read_text() for f in c["suite_files"]}
    assert read(h.ws, cell) == read(control.ws, ref)
    assert cell["budget"] == ref["budget"] and cell["final"]["mutant_status"] == ref["final"]["mutant_status"]


def test_two_interruptions_are_both_set_aside(tmp_path, monkeypatch):
    h = PilotHarness(tmp_path, monkeypatch)
    for extra_live_calls in (2, 1):                        # 2nd start replays 2 calls, then 1 live one
        with pytest.raises(KeyboardInterrupt):
            h.start("M1", extra_live_calls)
    h.start()
    ids = h.run_ids()
    assert len(set(ids)) == 3
    assert [a["run_id"] for a in h.cells()["M1"]["interrupted_attempts"]] == ids[:2]
    assert sorted(p.name for p in (h.ws / "gen" / "_interrupted").iterdir()) == sorted(ids[:2])
    assert h.cells()["M1"]["llm"]["cached_calls"] == 3


def test_interrupted_cell_write_is_not_taken_as_finished(tmp_path, monkeypatch):
    h = PilotHarness(tmp_path, monkeypatch)
    real = h.pilot.os.replace

    def interrupted(src, dst):
        if Path(dst).name == "HumanEval_0__M1.json":
            raise KeyboardInterrupt
        return real(src, dst)

    with monkeypatch.context() as m:
        m.setattr(h.pilot.os, "replace", interrupted)
        with pytest.raises(KeyboardInterrupt):
            h.start()
    assert "M1" not in h.cells()
    clients = h.start()
    assert clients["M1"].requests == []                     # everything replayed
    assert h.cells()["M1"]["llm"]["cached_calls"] == h.cells()["M1"]["llm"]["calls"]


def test_second_pilot_on_the_same_out_is_refused_while_one_runs(tmp_path, monkeypatch):
    h = PilotHarness(tmp_path, monkeypatch)
    h.out.mkdir(parents=True)
    with h.pilot.OutLock(h.out):
        with pytest.raises(RuntimeError, match="another pilot"):
            h.start()
    assert h.cells() == {}
    with h.pilot.OutLock(h.out):                            # released again
        pass


@pytest.mark.parametrize("which", ["sandbox", "mutmut"])
def test_ctrl_c_kills_the_running_child_process(ws, monkeypatch, which):
    import os
    import subprocess
    from mgtg.mutation.runner import run_mutmut
    from mgtg.validate.sandbox import run_pytest

    started = []
    real = subprocess.Popen.communicate

    def communicate(self, *a, **k):
        if not started:
            started.append(self)
            assert self.poll() is None                      # child is really running
            raise KeyboardInterrupt
        return real(self, *a, **k)

    (ws / "tests_m0" / "test_ref.py").write_text("import time\n\ndef test_slow():\n    time.sleep(60)\n")
    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    with pytest.raises(KeyboardInterrupt):
        if which == "sandbox":
            run_pytest(ws, ["tests_m0"], timeout_s=60)
        else:
            run_mutmut(ws, ["tests_m0"], 60, CFG.mutation.status_mapping)
    with pytest.raises(ProcessLookupError):
        os.killpg(started[0].pid, 0)


# -------------------------------------------------------------------------------------- D25 output caps

class _OllamaSession:
    """Minimal stand-in for requests.Session: records /api/chat bodies, answers with a valid suite."""
    def __init__(self):
        self.bodies = []

    def post(self, url, json=None, timeout=None):
        from types import SimpleNamespace
        if url.endswith("/api/show"):
            return SimpleNamespace(status_code=200, json=lambda: {"parameters": None})
        self.bodies.append(json)
        data = {"model": "m", "message": {"content": _json_suite()}, "done_reason": "stop",
                "prompt_eval_count": 10, "eval_count": 5}
        return SimpleNamespace(status_code=200, json=lambda: data, text="")


class _AnthropicMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        from types import SimpleNamespace
        self.calls.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=_json_suite())], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5), model="m", id="x",
                               _request_id="r", stop_details=None)


def _json_suite() -> str:
    return json.dumps(suite(GOOD))


def test_d25_config_caps_per_purpose():
    s = GenSettings.from_config(CFG, seed=1)
    caps = CFG.generation.output_caps   # values: D25, raised by D29 (checked in test_spend.py)
    assert s.output_caps == caps.model_dump()
    assert s.output_cap_for("initial_suite") == s.output_cap_for("more_suite") == caps.suite
    assert s.output_cap_for("kill_mutant") == caps.kill
    assert s.output_cap_for("repair_kill") == s.output_cap_for("repair_more") == s.output_cap_for("repair_initial") == caps.repair


@pytest.mark.parametrize("which", ["open", "closed"])
def test_d25_per_purpose_caps_reach_both_clients(ws, tmp_path, which, monkeypatch):
    from types import SimpleNamespace
    from mgtg.llm.dto import TestSuiteResponse
    from mgtg.llm.factory import make_client
    from mgtg.llm.prompts import SUITE_PROMPT, load_prompt
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    sent: list[int] = []
    if which == "open":
        client = make_client(CFG, "open", None, tmp_path, use_cache=False)
        client.session = sess = _OllamaSession()
        get_sent = lambda: [b["options"]["num_predict"] for b in sess.bodies]
        log_key = "num_predict"
    else:
        msgs_api = _AnthropicMessages()
        client = make_client(CFG, "closed", None, tmp_path, use_cache=False, sdk_client=SimpleNamespace(messages=msgs_api))
        get_sent = lambda: [c["max_tokens"] for c in msgs_api.calls]
        log_key = "max_tokens"
    ctx = make_ctx(ws, client, B=10)
    tpl = load_prompt(SUITE_PROMPT)
    for purpose in ("initial_suite", "more_suite", "kill_mutant", "repair_kill", "repair_more"):
        ctx.call([{"role": "user", "content": purpose}], TestSuiteResponse, purpose=purpose, prompt=tpl)
    sent = get_sent()
    caps = CFG.generation.output_caps
    assert sent == [caps.suite, caps.suite, caps.kill, caps.repair, caps.repair]
    logged = [json.loads(l)[log_key] for l in (ws.parent / "logs" / "m_fake_s1" / "llm_calls.jsonl").read_text().splitlines()]
    assert logged == sent
    # a request without a cap falls back to the client default (D21), so the override does not leak
    client.generate([{"role": "user", "content": "x"}], TestSuiteResponse)
    assert get_sent()[-1] == 2048


def test_d25_format_repair_keeps_the_cap_and_cap_is_in_the_cache_key(tmp_path):
    from mgtg.llm.dto import TestSuiteResponse
    from mgtg.llm.ollama_client import OllamaClient

    class Session(_OllamaSession):
        def __init__(self, texts):
            super().__init__()
            self.texts = list(texts)

        def post(self, url, json=None, timeout=None):
            from types import SimpleNamespace
            self.bodies.append(json)
            data = {"model": "m", "message": {"content": self.texts.pop(0)}, "done_reason": "stop",
                    "prompt_eval_count": 1, "eval_count": 1}
            return SimpleNamespace(status_code=200, json=lambda: data, text="")

    sess = Session(["not json", _json_suite(), _json_suite()])
    cache = ResponseCache(tmp_path / "cache")
    c = OllamaClient("m", None, num_predict=2048, session=sess, cache=cache)
    c._model_parameters_fetched = True
    res = c.generate([{"role": "user", "content": "x"}], TestSuiteResponse, seed=1, max_output_tokens=512)
    assert res.parsed is not None and res.n_calls == 2
    assert [b["options"]["num_predict"] for b in sess.bodies] == [512, 512]
    c.generate([{"role": "user", "content": "x"}], TestSuiteResponse, seed=1, max_output_tokens=1024)
    assert len(sess.bodies) == 3            # different cap -> cache miss, sent again
    with pytest.raises(ValueError):
        c.generate([{"role": "user", "content": "x"}], TestSuiteResponse, max_output_tokens=0)


# ------------------------------------------------------------------------- D26: missed-target feedback

def test_d26_entry_point_calls_in_source_order_deduplicated_and_capped():
    code = ("import solution\nfrom solution import f\n\ndef test_x():\n"
            "    assert f(3) == 1\n    assert f(1, k=2) == 0\n    assert f(3) == 1\n"
            "    assert solution.f('a') == 2\n    assert g(9) == 9\n"
            "    for v in [f(4), f(5), f(6)]:\n        assert v\n")
    calls = common.entry_point_calls(code, "f")
    assert calls == ["f(3)", "f(1, k=2)", "f('a')", "f(4)", "f(5)"]       # g() ignored, f(3) once, max 5
    assert len(common.entry_point_calls(code, "f", max_calls=2)) == 2


def test_d26_long_arguments_are_shortened():
    code = "def test_x():\n    assert f('" + "a" * 100 + "', [1, 2]) == 0\n"
    (call,) = common.entry_point_calls(code, "f", max_arg_chars=20)
    first, second = call[2:-1].split(", ", 1)
    assert len(first) == 20 and first.endswith("...") and second == "[1, 2]"


@pytest.mark.parametrize("code", ["def test_x(:\n", "def test_x():\n    g = f\n    assert g(1) == 1\n"])
def test_d26_feedback_falls_back_to_the_generic_text(code):
    assert common.entry_point_calls(code, "f") == []
    assert common.missed_target_feedback(code, "f", fallback="GENERIC") == "GENERIC"


def test_d26_feedback_names_the_calls_and_asks_for_a_different_input():
    one = common.missed_target_feedback("def test_x():\n    assert vowels_count('ACEDY') == 3\n", "vowels_count", "G")
    assert one.startswith("Your test passed on the mutant too: `vowels_count('ACEDY')` gives the same result")
    assert "on the original and the mutant" in one
    assert "Choose a different input that reaches the changed line and makes its outcome differ." in one
    two = common.missed_target_feedback("def test_x():\n    assert f(1) == f(2)\n", "f", "G")
    assert "`f(1)`, `f(2)` give the same result" in two


def test_d26_missed_target_repair_carries_the_calls_and_a_repair_is_still_made(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(SAME)], "repair": [KILLER], "more": [suite(MORE)]})
    s = run_m2(make_ctx(ws, llm, B=4))
    repair_msgs = [m for k, m in llm.requests if k == "repair"]
    assert repair_msgs, "a missed target still gets r = 1 repair"
    last = repair_msgs[0][-1]["content"]
    assert "`add_if_pos(2, 3)` gives the same result on the original and the mutant" in last
    rec = next(r for r in s["test_records"] if r["origin"] == "kill")
    assert rec["attempts"][0]["status"] == "missed_target"
    assert rec["attempts"][0]["feedback"] in last


def test_d26_kill_template_contains_the_new_input_rule():
    from mgtg.llm.prompts import KILL_PROMPT, load_prompt
    tpl = load_prompt(KILL_PROMPT)
    assert ("The mutant survives every current test, so no input that appears in the current tests can "
            "distinguish it.\nUse a new input that reaches the changed line and makes the result differ.") in tpl.system


# ----------------------------------------------------------------------------- D27: equal budget use

def test_d27_fallback_more_only_after_targeting_ends_and_spends_all_of_B(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(SAME)], "repair": [SAME], "more": [suite(MORE)]})
    s = run_m2(make_ctx(ws, llm, B=12))
    kinds = [k for k, _ in llm.requests]
    assert s["stop_reason"] == "all_survivors_targeted"
    assert s["budget"]["calls_used"] == 12 == len(llm.requests)
    first_more = kinds.index("more")
    assert "kill" not in kinds[first_more:]                    # no targeting after the fallback started
    assert s["targeting_end"]["calls_used"] == first_more      # fallback started right when targeting ended
    # every survivor of the last measured round had been targeted when the fallback began
    last = s["rounds"][-1]
    assert last["picks"] == [] and last["n_survivors"] == len(s["targeted"])
    assert s["fallback_calls"] == 12 - first_more > 0
    assert s["calls_per_phase"]["fallback_more"] == s["fallback_calls"]
    assert sum(s["calls_per_phase"].values()) == 12


def test_d27_every_call_and_record_carries_its_phase(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(SAME)], "repair": [SAME], "more": [suite(MORE)]})
    s = run_m2(make_ctx(ws, llm, B=8))
    phase_of = {"initial": "initial", "kill": "targeting", "more": "fallback_more"}
    calls = _logged_calls(ws)
    assert len(calls) == 8
    for c, (kind, _) in zip(calls, llm.requests):
        if kind in phase_of:
            assert c["context"]["phase"] == phase_of[kind]
    assert {c["context"]["phase"] for c in calls} == {"initial", "targeting", "fallback_more"}
    assert {r["origin"]: r["phase"] for r in s["test_records"]} == {"initial": "initial", "kill": "targeting",
                                                                    "more": "fallback_more"}


def test_d27_targeting_end_ms_is_the_last_round_measurement(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(SAME)], "repair": [SAME], "more": [suite(MORE)]})
    s = run_m2(make_ctx(ws, llm, B=10))
    te, last = s["targeting_end"], s["rounds"][-1]
    assert te["reason"] == "all_survivors_targeted" and te["measured_by"] == "round mutmut run"
    assert te["n_mutants"] == last["n_mutants"]
    assert te["n_killed"] == last["n_mutants"] - last["n_survivors"]
    assert te["ms"] == pytest.approx(te["n_killed"] / te["n_mutants"])
    phases = [json.loads(l) for l in (ws.parent / "logs" / "m_fake_s1" / "phases.jsonl").read_text().splitlines()]
    assert phases[0]["targeting_end"] == te and phases[0]["fallback_calls"] == s["fallback_calls"]


def test_d27_no_fallback_when_targeting_uses_the_whole_budget(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "kill": [kill(SAME)], "repair": [SAME]})
    s = run_m2(make_ctx(ws, llm, B=3))
    assert s["stop_reason"] == "budget_exhausted" and "more" not in [k for k, _ in llm.requests]
    assert s["fallback_calls"] == 0 and "fallback_more" not in s["calls_per_phase"]
    assert s["targeting_end"]["measured_by"] == "final mutmut run"
    assert s["targeting_end"]["ms"] == s["final"]["ms"]


def test_d27_no_fallback_when_nothing_survives(ws, monkeypatch):
    from mgtg.mutation.runner import Mutant, MutmutRun
    killed = MutmutRun(status="ok", wall_clock_s=0.0, mutated_source="x",
                       mutants=[Mutant(name="solution.x__mutmut_1", status="killed", outcome="killed", diff="")])
    monkeypatch.setattr(GenContext, "mutmut", lambda self, test_paths=None: killed)
    llm = ScriptedLLM({"initial": [suite(GOOD)]})
    s = run_m2(make_ctx(ws, llm, B=6))
    assert s["stop_reason"] == "no_survivors" and [k for k, _ in llm.requests] == ["initial"]
    assert s["targeting_end"]["ms"] == 1.0 and s["fallback_calls"] == 0


def test_d27_m1_logs_initial_and_more_phases(ws):
    llm = ScriptedLLM({"initial": [suite(GOOD)], "more": [suite(MORE)]})
    s = run_m1(make_ctx(ws, llm, B=3))
    assert s["calls_per_phase"] == {"initial": 1, "more": 2}
    assert [c["context"]["phase"] for c in _logged_calls(ws)] == ["initial", "more", "more"]
