"""Budget and accounting logic of generators/common.py, without mutmut or a sandbox (M8).

The model client and the validation step are replaced by stubs, so each test checks only the bookkeeping: what is
charged to B, which seed / cap / context a request carries, which version of a repaired test is kept, and what the
cell summary reports. End-to-end behaviour with the real sandbox and mutmut is in test_generators.py.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from mgtg.config import load_config
from mgtg.generators import common
from mgtg.generators.common import (Attempt, BudgetExhausted, CallBudget, GenContext, GenSettings, Target,
                                    TestRecord, call_seed, cell_summary, unparsed_status)
from mgtg.llm.base import LLMResult, RunLogger, Usage
from mgtg.llm.dto import GeneratedTest, TestSuiteResponse
from mgtg.llm.prompts import REPAIR_PROMPT, SUITE_PROMPT, load_prompt
from mgtg.validate.ast_filter import FilterPolicy

CFG = load_config(Path(__file__).resolve().parents[1] / "config.yaml")
CAPS = {"suite": 11, "kill": 22, "repair": 33}
TARGET = Target(name="solution.x_f__mutmut_1", diff="-a\n+b", mutated_source="src")
MSGS = [{"role": "user", "content": "write a test"}]


def gen(name: str = "test_a", code: str = "def test_a():\n    assert f(1) == 1\n") -> GeneratedTest:
    return GeneratedTest(test_name=name, test_code=code, target_behavior="b")


def result(parsed=None, *, n_calls=1, raw="RAW", **kw) -> LLMResult:
    return LLMResult(parsed=parsed, raw_texts=["first", "middle", raw], usage=Usage(n_calls=n_calls), **kw)


class StubClient:
    provider, model, max_format_repairs = "stub", "stub-1", 1

    def __init__(self, *results: LLMResult):
        self.results, self.seen = list(results), []

    def generate(self, messages, response_model, **kw):
        self.seen.append({"messages": messages, "response_model": response_model, **kw})
        return self.results.pop(0)


@pytest.fixture
def make(tmp_path):
    def _make(*results, B=10, r=1, keep_missed=True, **over) -> GenContext:
        base = GenSettings.from_config(CFG, seed=4, B=B)
        settings = GenSettings(**{**base.__dict__, "r": r, "keep_missed_target": keep_missed,
                                  "output_caps": CAPS, **over})
        ctx = GenContext(workspace=tmp_path / "ws", cut_id="T/0", entry_point="f", client=StubClient(*results),
                         policy=FilterPolicy.from_config(CFG.validation), settings=settings,
                         logger=RunLogger(tmp_path / "logs"), label="cell", run_id="run")
        ctx.create_suite_dir()
        return ctx
    return _make


def script_validation(ctx: GenContext, *attempts: Attempt) -> list:
    """Replace the sandboxed validation step by fixed outcomes; returns the (test, attempt, target) it was given."""
    queue, seen = list(attempts), []

    def validate(test, attempt, target):
        seen.append((test, attempt, target))
        att = queue.pop(0)
        return att, att.test_name, f"code {attempt}"
    ctx.validate = validate
    return seen


def logged(ctx: GenContext, stream: str) -> list[dict]:
    names = [p.name for p in ctx.logger.run_dir.iterdir()]     # exact name: macOS file systems ignore case
    assert f"{stream}.jsonl" in names
    return [json.loads(line) for line in (ctx.logger.run_dir / f"{stream}.jsonl").read_text().splitlines()]


ACCEPTED = Attempt(0, "test_a", "accepted", passes_original=True)
FAILED = Attempt(0, "test_a", "original_failed", "assert 1 == 2")
MISSED = Attempt(0, "test_a", "missed_target", "GENERIC", passes_original=True, kills_target=False)
KILLS = Attempt(1, "test_b", "accepted", passes_original=True, kills_target=True)


# --------------------------------------------------------------------------------------- budget and seeds

def test_budget_accepts_exactly_the_limit_and_keeps_its_count_on_refusal():
    b = CallBudget(3)
    b.charge(1)
    b.charge(2)
    assert (b.used, b.remaining) == (3, 0)
    with pytest.raises(BudgetExhausted, match=r"charging 1 calls would exceed B=3 \(used 3\)"):
        b.charge(1)
    assert b.used == 3


@pytest.mark.parametrize("purpose, group", [("kill_mutant", "kill"), ("repair_kill", "repair"),
                                            ("repair_initial", "repair"), ("initial_suite", "suite"),
                                            ("more_suite", "suite")])
def test_output_cap_follows_the_purpose(make, purpose, group):
    assert make().settings.output_cap_for(purpose) == CAPS[group]


def test_call_seed_formula_and_bounds():
    assert (call_seed(3, 1), call_seed(3, 999)) == (3001, 3999)
    for bad in (0, 1000):
        with pytest.raises(ValueError, match=r"^call_seq must be in 1..999$"):
            call_seed(3, bad)


@pytest.mark.parametrize("flags, status", [({"truncated": True}, "truncated"), ({"refused": True}, "refused"),
                                           ({}, "no_parse")])
def test_unparsed_status(flags, status):
    assert unparsed_status(result(**flags)) == status


# ---------------------------------------------------------------------------------------------- one request

def test_call_passes_seed_cap_and_context_and_sums_all_usage(make):
    u1 = Usage(n_calls=2, input_tokens=10, output_tokens=20, latency_s=1.5, cached_latency_s=0.5, n_cached=1,
               n_warnings=2, n_truncated=3, n_timeouts=4, n_refused=5)
    u2 = Usage(n_calls=1, input_tokens=1, output_tokens=2, latency_s=0.25, cached_latency_s=0.125, n_cached=2,
               n_warnings=3, n_truncated=4, n_timeouts=5, n_refused=6, tokens_unknown=True)
    first = LLMResult(parsed=gen(), raw_texts=["x"], usage=u1)
    ctx = make(first, LLMResult(parsed=None, raw_texts=["y"], usage=u2), B=4)
    tpl = load_prompt(SUITE_PROMPT)
    assert ctx.call(MSGS, TestSuiteResponse, "initial_suite", tpl, {"round": 7}) is first
    assert ctx.usage.tokens_unknown is False
    ctx.phase = "more"
    ctx.call(MSGS, GeneratedTest, "repair_more", tpl)

    a, b = ctx.client.seen
    assert a == {"messages": MSGS, "response_model": TestSuiteResponse, "seed": 4001, "purpose": "initial_suite",
                 "prompt_name": tpl.name, "prompt_sha256": tpl.sha256, "max_format_repairs": 1,
                 "max_output_tokens": CAPS["suite"],
                 "context": {"cut_id": "T/0", "cell": "cell", "call_seq": 1, "run_seed": 4, "phase": "initial",
                             "round": 7}}
    assert b["seed"] == 4002 and b["context"]["call_seq"] == 2 and b["context"]["phase"] == "more"
    assert b["max_output_tokens"] == CAPS["repair"] and b["response_model"] is GeneratedTest
    assert ctx.budget.used == 3 and ctx.call_seq == 2 and ctx.phase_calls == {"initial": 2, "more": 1}
    assert asdict(ctx.usage) == {
        "n_calls": 3, "input_tokens": 11, "output_tokens": 22, "latency_s": 1.75, "cached_latency_s": 0.625,
        "n_cached": 3, "n_warnings": 5, "n_truncated": 7, "n_timeouts": 9, "n_refused": 11, "tokens_unknown": True}


def test_calls_of_one_phase_add_up(make):
    ctx = make(result(n_calls=2), result(n_calls=1))
    for _ in range(2):
        ctx.call(MSGS, GeneratedTest, "more_suite", load_prompt(SUITE_PROMPT))
    assert ctx.phase_calls == {"initial": 3}


def test_unknown_token_counts_stay_flagged_for_the_whole_cell(make):
    unknown = LLMResult(parsed=None, raw_texts=[""], usage=Usage(n_calls=1, tokens_unknown=True))
    ctx = make(unknown, result())
    for _ in range(2):
        ctx.call(MSGS, GeneratedTest, "more_suite", load_prompt(SUITE_PROMPT))
    assert ctx.usage.tokens_unknown is True


def test_format_repairs_are_limited_by_what_is_left_of_B(make):
    ctx = make(result(), result(), result(), B=3)
    ctx.client.max_format_repairs = 5
    for _ in range(3):
        ctx.call(MSGS, GeneratedTest, "more_suite", load_prompt(SUITE_PROMPT))
    assert [s["max_format_repairs"] for s in ctx.client.seen] == [2, 1, 0]
    with pytest.raises(BudgetExhausted, match="^no LLM calls left$"):
        ctx.call(MSGS, GeneratedTest, "more_suite", load_prompt(SUITE_PROMPT))
    assert len(ctx.client.seen) == 3 and ctx.call_seq == 3         # nothing sent, nothing counted


def test_elapsed_time_is_the_sum_over_calls(make, monkeypatch):
    clock = iter([10.0, 12.0, 20.0, 25.0])
    monkeypatch.setattr(common.time, "monotonic", lambda: next(clock))
    ctx = make(result(), result())
    for _ in range(2):
        ctx.call(MSGS, GeneratedTest, "more_suite", load_prompt(SUITE_PROMPT))
    assert ctx.llm_elapsed_s == 7.0


# -------------------------------------------------------------------------------- validate, repair, keep/drop

def test_accepted_at_once_needs_no_repair(make):
    ctx = make()
    seen = script_validation(ctx, ACCEPTED)
    test = gen()
    rec = ctx.process_test(test, MSGS, "RAW", "initial", 3)
    assert seen == [(test, 0, None)] and ctx.client.seen == []
    assert asdict(rec) == {
        "seq": 1, "origin": "initial", "call_seq": 3, "target_mutant": None, "phase": "initial",
        "status": "accepted", "final_name": "test_a", "file": "gen/run/cell/test_a.py", "n_repairs": 0,
        "first_attempt_valid": True, "final_valid": True, "first_attempt_kills_target": None,
        "final_kills_target": None, "final_reason": "", "attempts": [asdict(ACCEPTED)]}
    assert (ctx.suite_dir / "test_a.py").read_text() == "code 0" and ctx.accepted == {"test_a": "code 0"}
    assert logged(ctx, "tests") == [{"cell": "cell", "cut_id": "T/0", **asdict(rec)}] and ctx.records == [rec]


def test_failed_test_is_repaired_with_the_error_and_the_repair_is_kept(make):
    fixed = gen("test_b")
    ctx = make(result(fixed))
    seen = script_validation(ctx, Attempt(**asdict(FAILED)), Attempt(1, "test_b", "accepted", passes_original=True))
    rec = ctx.process_test(gen(), MSGS, "ANSWER", "more", 2)
    assert [(s[0].test_name, s[1]) for s in seen] == [("test_a", 0), ("test_b", 1)]
    (req,) = ctx.client.seen
    tpl = load_prompt(REPAIR_PROMPT)
    assert req["messages"] == MSGS + [{"role": "assistant", "content": "ANSWER"}] + tpl.render(
        error="assert 1 == 2", test_name="test_a", mutant_clause="", entry_point="f")
    assert req["purpose"] == "repair_more" and req["response_model"] is GeneratedTest
    assert (req["prompt_name"], req["prompt_sha256"]) == (tpl.name, tpl.sha256)
    assert {k: req["context"][k] for k in ("test_seq", "repair", "target_mutant")} == {
        "test_seq": 1, "repair": 1, "target_mutant": None}
    assert rec.attempts[0].feedback == "assert 1 == 2"
    assert (rec.status, rec.final_name, rec.n_repairs) == ("accepted", "test_b", 1)
    assert (rec.first_attempt_valid, rec.final_valid) == (False, True)
    assert MSGS == [{"role": "user", "content": "write a test"}]                       # caller's list untouched


def test_a_reasonless_failure_sends_its_status_as_the_error(make):
    ctx = make(result(gen()))
    script_validation(ctx, Attempt(0, "test_a", "original_timeout"), ACCEPTED)
    rec = ctx.process_test(gen(), MSGS, "RAW", "more", 1)
    assert rec.attempts[0].feedback == "original_timeout"


def test_second_repair_continues_the_conversation_with_the_last_raw_answer(make):
    ctx = make(result(gen(), raw="SECOND"), result(gen()), r=2)
    script_validation(ctx, Attempt(**asdict(FAILED)), Attempt(1, "test_a", "original_error", "E2"),
                      Attempt(2, "test_a", "original_failed", "E3 is not X"))
    rec = ctx.process_test(gen(), MSGS, "RAW", "more", 1)
    one, two = ctx.client.seen
    assert two["messages"][: len(one["messages"])] == one["messages"]
    assert two["messages"][len(one["messages"])] == {"role": "assistant", "content": "SECOND"}
    assert "E2" in two["messages"][-1]["content"] and two["context"]["repair"] == 2
    assert rec.n_repairs == 2 and len(rec.attempts) == 3
    assert (rec.status, rec.final_reason, rec.final_valid) == ("rejected", "original_failed: E3 is not X", False)
    assert rec.final_kills_target is None and rec.file is None and ctx.accepted == {}


def test_no_repair_is_sent_without_budget(make):
    ctx = make(B=1)
    ctx.budget.charge(1)
    script_validation(ctx, Attempt(**asdict(FAILED)))
    rec = ctx.process_test(gen(), MSGS, "RAW", "more", 1)
    assert rec.n_repairs == 0 and rec.attempts[0].feedback is None and ctx.client.seen == []


def test_the_last_call_of_B_may_still_be_a_repair(make):
    ctx = make(result(gen()), B=1)
    script_validation(ctx, Attempt(**asdict(FAILED)), ACCEPTED)
    assert ctx.process_test(gen(), MSGS, "RAW", "more", 1).status == "accepted" and ctx.budget.remaining == 0


@pytest.mark.parametrize("flags, status", [({"truncated": True}, "truncated"), ({"refused": True}, "refused"),
                                           ({}, "no_parse")])
def test_unusable_repair_answer_ends_the_repair_loop(make, flags, status):
    ctx = make(result(None, error="why", **flags), r=3)
    script_validation(ctx, Attempt(**asdict(FAILED)))
    rec = ctx.process_test(gen(), MSGS, "RAW", "more", 1)
    assert asdict(rec.attempts[1]) == asdict(Attempt(1, "test_a", status, "why"))
    assert (rec.status, rec.final_reason) == ("rejected", f"{status}: why")


def test_unusable_repair_answer_without_error_text(make):
    ctx = make(result(None))
    script_validation(ctx, Attempt(**asdict(FAILED)))
    rec = ctx.process_test(gen(), MSGS, "RAW", "more", 1)
    assert rec.attempts[1].reason == "" and rec.final_reason == "no_parse"


def test_missed_target_gets_the_calls_as_feedback_and_a_later_kill_replaces_it(make):
    ctx = make(result(gen("test_b")))
    ctx.phase = "targeting"
    seen = script_validation(ctx, Attempt(**asdict(MISSED)), KILLS)
    # process_test reads the calls from the validated code, which the stub sets to "code <n>": generic fallback
    rec = ctx.process_test(gen(), MSGS, "RAW", "kill", 5, TARGET)
    (req,) = ctx.client.seen
    assert "GENERIC" in req["messages"][-1]["content"]
    assert "passes on the original code and fails on the mutant shown before" in req["messages"][-1]["content"]
    assert req["purpose"] == "repair_kill" and req["context"]["target_mutant"] == TARGET.name
    assert [s[2] for s in seen] == [TARGET, TARGET]
    assert (rec.target_mutant, rec.phase, rec.origin, rec.call_seq) == (TARGET.name, "targeting", "kill", 5)
    assert (rec.status, rec.final_name, rec.final_kills_target) == ("accepted", "test_b", True)
    assert rec.first_attempt_kills_target is False and rec.first_attempt_valid is True
    assert list(ctx.accepted) == ["test_b"]


def test_missed_target_feedback_uses_the_entry_point(make):
    ctx = make(result(None))
    att = Attempt(**asdict(MISSED))
    ctx.validate = lambda test, attempt, target: (att, "test_a", "def test_a():\n    assert f(41) == 1\n")
    rec = ctx.process_test(gen(), MSGS, "RAW", "kill", 1, TARGET)
    assert "`f(41)` gives the same result" in rec.attempts[0].feedback
    assert rec.status == "accepted_missed_target"            # the first version is kept after a useless repair


def test_first_missed_version_is_kept_when_the_repair_misses_too(make):
    ctx = make(result(gen("test_b")))
    script_validation(ctx, Attempt(**asdict(MISSED)),
                      Attempt(1, "test_b", "missed_target", "SECOND", passes_original=True, kills_target=False))
    rec = ctx.process_test(gen(), MSGS, "RAW", "kill", 1, TARGET)
    assert (rec.status, rec.final_name, rec.final_reason) == ("accepted_missed_target", "test_a", "GENERIC")
    assert rec.final_valid is True and rec.final_kills_target is False


def test_missed_target_is_dropped_when_d3_is_switched_off(make):
    ctx = make(keep_missed=False, r=0)
    script_validation(ctx, Attempt(**asdict(MISSED)))
    rec = ctx.process_test(gen(), MSGS, "RAW", "kill", 1, TARGET)
    assert (rec.status, rec.final_reason) == ("rejected", "missed_target: GENERIC")
    assert rec.final_kills_target is False and rec.final_valid is False and ctx.accepted == {}


def test_records_are_numbered_in_order(make):
    ctx = make()
    script_validation(ctx, ACCEPTED, ACCEPTED)
    ctx.record_unparsed_call("initial", 1, "x")
    for _ in range(2):
        ctx.process_test(gen(), MSGS, "RAW", "more", 2)
    ctx.record_unparsed_call("more", 3, "x")
    assert [r.seq for r in ctx.records] == [1, 2, 3, 4]


# ---------------------------------------------------------------------------------------- unparsed answers

def test_unparsed_call_is_recorded_as_a_rejected_test(make):
    ctx = make()
    ctx.phase = "targeting"
    ctx.record_unparsed_call("more", 2, "bad json")
    ctx.record_unparsed_call("kill", 3, "cut", TARGET, status="truncated")
    blank = {"final_name": None, "file": None, "n_repairs": 0, "first_attempt_valid": False, "final_valid": False,
             "first_attempt_kills_target": None, "phase": "targeting", "status": "rejected"}
    assert [asdict(r) for r in ctx.records] == [
        {**blank, "seq": 1, "origin": "more", "call_seq": 2, "target_mutant": None, "final_kills_target": None,
         "final_reason": "no_parse: bad json", "attempts": [asdict(Attempt(0, "", "no_parse", "bad json"))]},
        {**blank, "seq": 2, "origin": "kill", "call_seq": 3, "target_mutant": TARGET.name,
         "final_kills_target": False, "final_reason": "truncated: cut",
         "attempts": [asdict(Attempt(0, "", "truncated", "cut"))]}]
    assert logged(ctx, "tests") == [{"cell": "cell", "cut_id": "T/0", **asdict(r)} for r in ctx.records]


# --------------------------------------------------------------------------------------------- cell summary

def test_cell_summary_reports_every_count(make):
    ctx = make(B=9)
    ctx.budget.charge(6)
    ctx.phase_calls = {"initial": 1, "more": 5}
    ctx.usage = Usage(n_calls=6, input_tokens=100, output_tokens=50, latency_s=3.12349, cached_latency_s=1.01149,
                      n_cached=2, n_warnings=3, n_truncated=4, n_timeouts=5, n_refused=7, tokens_unknown=True)
    ctx.llm_elapsed_s, ctx.validation_s, ctx.mutmut_s = 2.22249, 4.44449, 5.55549
    ok = dict(final_valid=True, first_attempt_valid=True)
    ctx.records = [
        TestRecord(1, "initial", 1, None, status="accepted", attempts=[Attempt(0, "a", "accepted")], **ok),
        TestRecord(2, "initial", 1, None, status="accepted", final_valid=True, n_repairs=2,
                   attempts=[Attempt(0, "b", "x", renamed_from="a"), Attempt(1, "b", "accepted")]),
        TestRecord(3, "kill", 2, "m", status="accepted_missed_target", **ok),
        TestRecord(4, "more", 3, None, status="rejected", final_reason="rejected_static: line 1: [import] os",
                   n_repairs=1),
        TestRecord(5, "more", 3, None, status="rejected", final_reason="rejected_static: b"),
        TestRecord(6, "more", 4, None, status="rejected", final_reason="no_parse: x"),
        TestRecord(7, "more", 4, None, status="rejected"),
    ]
    ctx.accepted = {"test_b": "", "test_a": ""}
    s = cell_summary(ctx, "M1", "why", 10.10149, {"ms": 0.5}, extra={"rounds": [1]})
    assert s == {
        "cut_id": "T/0", "method": "M1", "cell": "cell", "seed": 4, "provider": "stub", "model": "stub-1",
        "budget": {"B": 9, "k": CFG.budget.k, "r": 1, "calls_used": 6}, "stop_reason": "why",
        "calls_per_phase": {"initial": 1, "more": 5},
        "tests": {"generated": 7, "accepted": 2, "accepted_missed_target": 1, "rejected": 4, "kept": 3,
                  "first_attempt_valid": 2, "final_valid": 3, "valid_after_repair": 1, "repair_calls": 3,
                  "renamed": 1, "reject_reasons": {"no_parse": 1, "rejected_static": 2, "unknown": 1}},
        "llm": {"calls": 6, "input_tokens": 100, "output_tokens": 50, "tokens_unknown": True, "cached_calls": 2,
                "calls_with_warnings": 3, "truncated_calls": 4, "timed_out_calls": 5, "refused_calls": 7,
                "model_latency_s": 3.123, "live_latency_s": 2.112, "cached_latency_s": 1.011,
                "measured_elapsed_s": 2.222},
        "timing": {"wall_clock_s": 10.101, "validation_s": 4.444, "mutmut_s": 5.555, "uncached_equivalent_s": 11.113},
        "suite_dir": "gen/run/cell", "suite_files": ["gen/run/cell/test_a.py", "gen/run/cell/test_b.py"],
        "final": {"ms": 0.5}, "rounds": [1], "test_records": [asdict(r) for r in ctx.records]}
    assert list(s["tests"]["reject_reasons"]) == ["no_parse", "rejected_static", "unknown"]   # sorted
    assert s["calls_per_phase"] is not ctx.phase_calls
    assert "rounds" not in cell_summary(ctx, "M1", "why", 1.0, {})
