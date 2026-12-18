"""Spending control for the paid model (mgtg.llm.spend) and its use in the Anthropic client and the pilot.

Every test uses a fake SDK object: no request ever leaves the process."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import anthropic
import pytest
import yaml

from mgtg.config import Price, load_config
from mgtg.llm.anthropic_client import AnthropicClient
from mgtg.llm.base import LLMError, ResponseCache, RunLogger
from mgtg.llm.dto import TestSuiteResponse
from mgtg.llm.spend import (INPUT_OVERHEAD_TOKENS, SpendCapReached, SpendLedger, input_token_upper_bound,
                            request_cost_usd, summarize)

ROOT = Path(__file__).resolve().parents[1]
CFG = load_config(ROOT / "config.yaml")
PRICE = Price(input=0.10, output=0.50, long_context_threshold_tokens=100_000, input_long_context=0.50,
              output_long_context=2.50)
MSGS = [{"role": "system", "content": "sys"}, {"role": "user", "content": "write tests"}]
SUITE = json.dumps({"tests": [{"test_name": "test_add", "test_code": "from solution import add\n\ndef test_add():\n"
                                                                      "    assert add(1, 2) == 3\n",
                               "target_behavior": "adds"}]})


# ------------------------------------------------------------------------------------------- prices

def test_request_cost_uses_per_million_prices_and_the_long_context_tier():
    assert request_cost_usd(PRICE, 10_000, 0) == pytest.approx(0.001)
    assert request_cost_usd(PRICE, 0, 1_000_000) == pytest.approx(0.50)
    assert request_cost_usd(PRICE, 100_000, 1000) == pytest.approx(0.01 + 0.0005)
    # above the threshold both rates switch
    assert request_cost_usd(PRICE, 100_001, 1000) == pytest.approx(100_001 * 0.5e-6 + 1000 * 2.5e-6)


def test_request_cost_refuses_tbd_prices():
    with pytest.raises(ValueError, match="TBD"):
        request_cost_usd(Price(input="TBD", output=0.5), 1, 1)


def test_input_upper_bound_is_at_least_the_prompt_bytes():
    msgs = [{"role": "user", "content": "äöü" * 100}]
    up = input_token_upper_bound(msgs, {"type": "object"})
    assert up >= len("äöü".encode()) * 100 + INPUT_OVERHEAD_TOKENS


def test_config_has_the_d29_caps_and_a_positive_spend_cap():
    caps = CFG.generation.output_caps
    assert (caps.suite, caps.kill, caps.repair) == (4096, 4096, 1024)   # D29, kill raised by D31
    assert CFG.spending.max_cost_usd > 0
    assert CFG.spending.experiment_max_cost_usd == 4.00                  # D33 (updated)


# ------------------------------------------------------------------------------------------- ledger

def _ledger(tmp_path, cap=1.0, name="spend.jsonl") -> SpendLedger:
    return SpendLedger(tmp_path / name, cap, PRICE, run_id="r1")


def test_ledger_pending_then_completed_counts_actual_cost(tmp_path):
    led = _ledger(tmp_path)
    rid = led.begin(1000, 2000)
    assert [r["event"] for r in led.records()] == ["pending"]
    worst = led.records()[0]["worst_case_usd"]
    assert worst == pytest.approx(request_cost_usd(PRICE, 1000, 2000))
    assert led.summary()["spent_usd"] == pytest.approx(worst)        # in flight: worst case
    cost = led.complete(rid, 300, 50)
    s = led.summary()
    assert cost == pytest.approx(request_cost_usd(PRICE, 300, 50))
    assert s["spent_usd"] == pytest.approx(cost) and s["completed"] == 1 and s["interrupted"] == 0
    assert (s["input_tokens"], s["output_tokens"]) == (300, 50)


def test_interrupted_and_failed_requests_count_at_their_worst_case(tmp_path):
    led = _ledger(tmp_path)
    a = led.begin(1000, 4096)          # never completed: interrupted mid-flight
    b = led.begin(2000, 1024)
    led.fail(b, "HTTP 529")
    s = led.summary()
    wa, wb = (r["worst_case_usd"] for r in led.records() if r["event"] == "pending")
    assert s["interrupted"] == 1 and s["failed"] == 1
    assert s["spent_usd"] == pytest.approx(wa + wb) == pytest.approx(s["unfinished_worst_case_usd"])
    assert a != b


def test_completed_without_token_counts_counts_at_worst_case(tmp_path):
    led = _ledger(tmp_path)
    rid = led.begin(1000, 1000)
    led.complete(rid, None, 10)
    assert led.summary()["spent_usd"] == pytest.approx(led.records()[0]["worst_case_usd"])


def test_cap_refuses_before_sending_and_logs_the_refusal(tmp_path):
    worst = request_cost_usd(PRICE, 1000, 4096)
    led = _ledger(tmp_path, cap=worst * 1.5)
    led.complete(led.begin(1000, 4096), 1000, 4096)        # spend = worst
    with pytest.raises(SpendCapReached, match="not sent"):
        led.begin(1000, 4096)                                # worst + worst > 1.5 worst
    events = [r["event"] for r in led.records()]
    assert events == ["pending", "completed", "refused"]
    assert led.summary()["refused"] == 1 and led.summary()["requests_sent"] == 1


def test_spend_survives_a_new_ledger_object_and_a_cut_last_line(tmp_path):
    led = _ledger(tmp_path)
    led.complete(led.begin(500, 500), 500, 500)
    with open(led.path, "a") as fh:
        fh.write('{"event": "pending", "id": "x", "worst_c')    # crash mid-write
    again = _ledger(tmp_path)
    assert again.summary()["spent_usd"] == pytest.approx(request_cost_usd(PRICE, 500, 500))


def test_summarize_ignores_completions_without_a_pending_line():
    s = summarize([{"event": "completed", "id": "z", "cost_usd": 9.0, "input_tokens": 1, "output_tokens": 1}], 1.0)
    assert s["actual_usd"] == 0 and s["requests_sent"] == 0


def test_ledger_rejects_a_non_positive_cap(tmp_path):
    with pytest.raises(ValueError):
        SpendLedger(tmp_path / "s.jsonl", 0, PRICE)


# ------------------------------------------------------------------------------- Anthropic + ledger

def _reply(text=SUITE, out_tokens=45, stop="end_turn"):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=321, output_tokens=out_tokens),
                           model="claude-haiku-5-5", id="msg_1", _request_id="req_1", stop_details=None)


class FakeMessages:
    """Fake `client.messages`: records what the ledger held at the moment each request was sent."""

    def __init__(self, ledger: SpendLedger | None, replies):
        self.ledger, self.replies, self.calls, self.ledger_at_send = ledger, list(replies), [], []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.ledger is not None:
            self.ledger_at_send.append([r["event"] for r in self.ledger.records()])
        r = self.replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r


def _client(tmp_path, ledger, replies, **kw):
    fake = FakeMessages(ledger, replies)
    c = AnthropicClient("claude-haiku-5-5", sdk_client=SimpleNamespace(messages=fake),
                        logger=RunLogger(tmp_path / "logs"), spend_ledger=ledger, **kw)
    return c, fake


def test_pending_is_written_before_the_request_and_completed_after(tmp_path):
    led = _ledger(tmp_path)
    c, fake = _client(tmp_path, led, [_reply()])
    res = c.generate(MSGS, TestSuiteResponse, max_output_tokens=1024)
    assert res.parsed is not None
    assert fake.ledger_at_send == [["pending"]]
    recs = led.records()
    assert [r["event"] for r in recs] == ["pending", "completed"]
    assert recs[0]["max_output_tokens"] == 1024 == fake.calls[0]["max_tokens"]
    assert recs[0]["input_tokens_upper"] >= sum(len(m["content"]) for m in MSGS) + INPUT_OVERHEAD_TOKENS
    assert recs[1]["cost_usd"] == pytest.approx(request_cost_usd(PRICE, 321, 45))
    line = json.loads((tmp_path / "logs" / "llm_calls.jsonl").read_text())
    assert line["provider_meta"]["spend_id"] == recs[0]["id"]


def test_refused_request_is_never_sent_and_propagates(tmp_path):
    led = _ledger(tmp_path, cap=1e-9)
    c, fake = _client(tmp_path, led, [_reply()])
    with pytest.raises(SpendCapReached):
        c.generate(MSGS, TestSuiteResponse)
    assert fake.calls == [] and [r["event"] for r in led.records()] == ["refused"]
    assert not issubclass(SpendCapReached, LLMError)


def test_format_repair_requests_are_charged_too(tmp_path):
    led = _ledger(tmp_path)
    c, fake = _client(tmp_path, led, [_reply(text="not json"), _reply()], max_format_repairs=1)
    res = c.generate(MSGS, TestSuiteResponse)
    assert res.parsed is not None and res.n_calls == 2
    assert led.summary()["completed"] == 2


def test_cache_hits_are_not_charged(tmp_path):
    led = _ledger(tmp_path)
    cache = ResponseCache(tmp_path / "cache")
    c, fake = _client(tmp_path, led, [_reply()], cache=cache)
    c.generate(MSGS, TestSuiteResponse, seed=1)
    c2, fake2 = _client(tmp_path, led, [], cache=cache)
    c2.generate(MSGS, TestSuiteResponse, seed=1)
    assert fake2.calls == [] and led.summary()["requests_sent"] == 1


def test_transport_errors_write_a_failed_record(tmp_path):
    import httpx2
    req = httpx2.Request("POST", "https://api.example.invalid/v1/messages")
    led = _ledger(tmp_path)
    c, _ = _client(tmp_path, led, [anthropic.APIConnectionError(request=req)])
    with pytest.raises(LLMError):
        c.generate(MSGS, TestSuiteResponse)
    s = led.summary()
    assert s["failed"] == 1 and s["spent_usd"] == pytest.approx(led.records()[0]["worst_case_usd"])

    led2 = _ledger(tmp_path, name="s2.jsonl")
    c2, _ = _client(tmp_path, led2, [anthropic.APITimeoutError(request=req)])
    res = c2.generate(MSGS, TestSuiteResponse)          # a timeout is a failed attempt, not an exception
    assert res.parsed is None and led2.summary()["failed"] == 1

    led3 = _ledger(tmp_path, name="s3.jsonl")
    resp = httpx2.Response(529, request=req)
    c3, _ = _client(tmp_path, led3, [anthropic.APIStatusError("overloaded", response=resp, body=None)])
    with pytest.raises(LLMError, match="529"):
        c3.generate(MSGS, TestSuiteResponse)
    assert led3.summary()["failed"] == 1


def test_request_interrupted_mid_flight_stays_counted(tmp_path):
    led = _ledger(tmp_path)
    c, _ = _client(tmp_path, led, [KeyboardInterrupt()])
    with pytest.raises(KeyboardInterrupt):
        c.generate(MSGS, TestSuiteResponse, max_output_tokens=4096)
    s = _ledger(tmp_path).summary()                    # read back by a fresh process-like object
    assert s["interrupted"] == 1 and s["spent_usd"] == pytest.approx(led.records()[0]["worst_case_usd"])


def test_client_without_ledger_behaves_as_before(tmp_path):
    c, fake = _client(tmp_path, None, [_reply()])
    assert c.generate(MSGS, TestSuiteResponse).parsed is not None
    assert "spend_id" not in json.loads((tmp_path / "logs" / "llm_calls.jsonl").read_text())["provider_meta"]


# --------------------------------------------------------------------------------------- pilot (paid)

SOLUTION = ('def add_if_pos(a, b):\n    """Return a + b if a is positive, else b."""\n'
            "    if a > 0:\n        return a + b\n    return b\n")


def _t(name, body):
    return {"test_name": name, "test_code": f"from solution import add_if_pos\n\ndef {name}():\n{body}",
            "target_behavior": "x"}


GOOD = _t("test_basic", "    assert add_if_pos(2, 3) == 5\n")
KILLER = _t("test_boundary_one", "    assert add_if_pos(1, 3) == 4\n")


def _kind(messages):
    last = messages[-1]["content"]
    if last.startswith("Your test `"):
        return "repair"
    if "<mutant_diff>" in last:
        return "kill"
    return "suite"


class PaidRepo:
    """A one-task repo in tmp_path; `pilot.make_client` builds a real AnthropicClient on a fake SDK."""

    def __init__(self, root: Path, monkeypatch, max_cost: float, out_tokens: int = 45):
        from mgtg.generators import pilot
        self.pilot, self.root, self.mp = pilot, root, monkeypatch
        ws = root / "workspaces" / "humaneval" / "HumanEval_0"
        (ws / "tests_m0").mkdir(parents=True)
        (ws / "solution.py").write_text(SOLUTION)
        (ws / "tests_m0" / "test_ref.py").write_text("from solution import add_if_pos\n\ndef test_ref():\n"
                                                      "    assert add_if_pos(2, 3) == 5\n")
        (ws / "meta.json").write_text(json.dumps({"task_id": "HumanEval/0", "entry_point": "add_if_pos"}))
        (root / "results").mkdir()
        (root / "results" / "m2_census.json").write_text(
            json.dumps({"summary": {"n_cuts": 1, "mutmut_wall_clock_s_total": 1.0}, "cuts": []}))
        self.set_cap(max_cost)
        self.out = root / "results" / "haiku"
        self.argv = ["--config", str(root / "config.yaml"), "--tasks", "HumanEval/0", "--B", "4", "--out",
                     str(self.out), "--provider", "closed", "--estimate-from"]
        self.sent: list[dict] = []
        self.out_tokens = out_tokens
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-never-sent")
        monkeypatch.setattr(pilot, "make_client", self.fake_client)

    def set_cap(self, max_cost: float) -> None:
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
        cfg["spending"]["max_cost_usd"] = max_cost
        (self.root / "config.yaml").write_text(yaml.safe_dump(cfg))

    def fake_client(self, cfg, which, logger, base, use_cache=True, spend_ledger=None):
        assert which == "closed" and spend_ledger is not None
        repo = self

        class Msgs:
            def create(self, **req):
                repo.sent.append(req)
                kind = _kind(req["messages"])
                text = {"suite": json.dumps({"tests": [GOOD]}), "repair": json.dumps(KILLER),
                        "kill": json.dumps({"analysis": "a = 1", "test": KILLER})}[kind]
                return _reply(text=text, out_tokens=repo.out_tokens)

        return AnthropicClient(cfg.models.closed.model, sdk_client=SimpleNamespace(messages=Msgs()), logger=logger,
                               cache=ResponseCache(base / cfg.paths.cache / which) if use_cache else None,
                               spend_ledger=spend_ledger)


def test_paid_pilot_without_key_fails_with_one_line(tmp_path, monkeypatch, capsys):
    repo = PaidRepo(tmp_path, monkeypatch, 1.0)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert repo.pilot.main(repo.argv + ["--i-approve-paid-call"]) == repo.pilot.EXIT_NO_KEY
    out = capsys.readouterr().out.strip().splitlines()
    assert out == ["ANTHROPIC_API_KEY is not set (environment or .env): no paid call made."]
    assert repo.sent == [] and not repo.out.exists()


def test_paid_pilot_without_approval_prints_the_estimate_and_sends_nothing(tmp_path, monkeypatch, capsys):
    repo = PaidRepo(tmp_path, monkeypatch, 1.0)
    assert repo.pilot.main(repo.argv) == repo.pilot.EXIT_NOT_APPROVED
    out = capsys.readouterr().out
    assert "Paid-run estimate" in out and "upper bound" in out and "--i-approve-paid-call" in out
    assert "test-key-never-sent" not in out
    assert repo.sent == [] and not repo.out.exists()


def test_paid_pilot_stops_at_the_cap_keeps_finished_cells_and_resumes(tmp_path, monkeypatch, capsys):
    # every answer reports 4000 output tokens ($0.002); each request's worst case is ~$0.0025, so a $0.006 cap
    # allows two requests and refuses the third, inside the M1 cell (B = 4).
    repo = PaidRepo(tmp_path, monkeypatch, 0.006, out_tokens=4000)
    rc = repo.pilot.main(repo.argv + ["--i-approve-paid-call"])
    assert rc == repo.pilot.EXIT_SPEND_CAP
    cells = repo.pilot.load_cells(repo.out)["HumanEval_0"]
    assert set(cells) == {"M0"}                               # M0 kept, M1 unfinished, M2 not started
    led = repo.pilot.spend_ledger_for(load_config(tmp_path / "config.yaml"), repo.out)
    s = led.summary()
    assert s["refused"] == 1 and s["requests_sent"] == len(repo.sent) == 2
    assert s["spent_usd"] <= 0.006
    events = [json.loads(l)["event"] for l in (repo.out / "attempts.jsonl").read_text().splitlines()]
    assert events == ["started", "aborted_spend_cap"]
    text = capsys.readouterr().out
    assert "STOPPED, spend cap reached" in text and "Spend (from spend.jsonl)" in text
    m0_bytes = (repo.out / "cells" / "HumanEval_0__M0.json").read_bytes()

    repo.set_cap(1.0)                                          # raise the cap, same command again
    assert repo.pilot.main(repo.argv + ["--i-approve-paid-call"]) == 0
    cells = repo.pilot.load_cells(repo.out)["HumanEval_0"]
    assert set(cells) == {"M0", "M1", "M2"}
    assert (repo.out / "cells" / "HumanEval_0__M0.json").read_bytes() == m0_bytes
    assert cells["M1"]["cell"] == "m1_closed_s1" and cells["M1"]["budget"]["calls_used"] == 4
    s2 = led.summary()
    assert s2["requests_sent"] == len(repo.sent) and s2["completed"] == len(repo.sent)   # replays are free
    assert s2["spent_usd"] == pytest.approx(sum(request_cost_usd(CFG.prices_usd_per_mtok.closed, 321, 4000)
                                                for _ in repo.sent))
    manifest = json.loads((repo.out / "manifest.json").read_text())["runs"][-1]
    assert manifest["provider"] == "anthropic" and manifest["max_cost_usd"] == 1.0
    assert manifest["output_caps"]["suite"] == 4096 and manifest["ollama_version"] is None
    summary = json.loads((repo.out / "summary.json").read_text())
    assert summary["spend"]["completed"] == s2["completed"]


# ------------------------------------------------------------------------------------------ estimate

def test_paid_estimate_from_source_logs(tmp_path):
    from mgtg.generators import pilot
    src = tmp_path / "src_pilot"
    (src / "cells").mkdir(parents=True)
    calls = {"M1": [(False, 1000, 100, "x" * 3000), (False, 1200, 300, "y" * 5000)],
             "M2": [(True, 1000, 100, "x" * 3000), (False, 900, 50, "z" * 4000)]}
    for m, cs in calls.items():
        log = tmp_path / "runs" / f"HumanEval_0__{m}"
        log.mkdir(parents=True)
        log.joinpath("llm_calls.jsonl").write_text("\n".join(json.dumps(
            {"cached": c, "input_tokens": i, "output_tokens": o, "messages": [{"role": "user", "content": txt}]})
            for c, i, o, txt in cs))
        (src / "cells" / f"HumanEval_0__{m}.json").write_text(json.dumps({"log_dir": f"runs/HumanEval_0__{m}"}))
    est = pilot.paid_estimate(CFG, tmp_path, ["HumanEval_0"], 15, [src, tmp_path / "missing"])
    (row,) = est["per_task"]
    assert row["realistic"]["M1"]["calls"] == 2 and row["realistic"]["M2"]["calls"] == 1   # cached call is free
    assert row["realistic"]["M1"]["input_tokens"] == 2200
    assert row["upper"]["max_prompt_bytes_observed"] == 5000
    assert est["upper"]["calls"] == 30 and est["upper"]["output_tokens"] == 30 * 4096
    assert est["upper"]["usd"] > est["realistic"]["usd"]
    text = pilot.render_estimate(est, "claude-haiku-5-5")
    assert "HumanEval_0" in text and "$" in text
    # a task without source logs is reported as TBD, not guessed
    est2 = pilot.paid_estimate(CFG, tmp_path, ["HumanEval_9"], 15, [src])
    assert est2["upper"] is None and est2["realistic"] is None
    assert "TBD" in pilot.render_estimate(est2, "m")
