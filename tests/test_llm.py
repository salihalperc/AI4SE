"""Tests for the LLM layer with fake providers. No network, no paid API."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from mgtg.config import load_config
from mgtg.llm.anthropic_client import AnthropicClient
from mgtg.llm.base import Completion, LLMClient, LLMError, ResponseCache, RunLogger
from mgtg.llm.dto import GeneratedTest, KillMutantResponse, TestSuiteResponse, wire_schema
from mgtg.llm.factory import make_client
from mgtg.llm.ollama_client import OllamaClient
from mgtg.llm.prompts import (FORMAT_REPAIR_PROMPT, KILL_PROMPT, MORE_PROMPT, PROMPT_DIR, REPAIR_PROMPT,
                               SUITE_PROMPT, TASK_PROMPTS, load_prompt)

REPO = Path(__file__).resolve().parents[1]
GOOD_TEST = {"test_name": "test_add", "test_code": "from solution import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
             "target_behavior": "adds two numbers"}
GOOD_SUITE = json.dumps({"tests": [GOOD_TEST]})


class FakeLLM(LLMClient):
    provider = "fake"

    def __init__(self, replies: list[str], **kwargs):
        super().__init__(model="fake-1", temperature=0.2, **kwargs)
        self.replies = list(replies)
        self.requests: list[list[dict]] = []

    def _complete(self, messages, schema, seed):
        self.requests.append(messages)
        if not self.replies:
            raise AssertionError("FakeLLM called more often than scripted")
        return Completion(text=self.replies.pop(0), input_tokens=100, output_tokens=20, latency_s=0.01, model="fake-1")


MSGS = [{"role": "system", "content": "sys"}, {"role": "user", "content": "write tests"}]


def _log_lines(run_dir: Path) -> list[dict]:
    return [json.loads(l) for l in (run_dir / "llm_calls.jsonl").read_text().splitlines()]


# ------------------------------------------------------------------------------------------------ DTOs

def test_dto_accepts_valid_suite():
    s = TestSuiteResponse.model_validate_json(GOOD_SUITE)
    assert s.tests[0].test_name == "test_add"


@pytest.mark.parametrize("bad", [
    {"tests": []},                                                     # empty suite
    {"tests": [{**GOOD_TEST, "test_name": "add_test"}]},               # name must start with test_
    {"tests": [{**GOOD_TEST, "test_code": ""}]},                       # empty code
    {"tests": [{**GOOD_TEST, "extra": 1}]},                            # unknown field
    {"tests": [GOOD_TEST] * 11},                                       # too many tests
    {"suite": [GOOD_TEST]},                                            # wrong key
])
def test_dto_rejects_malformed(bad):
    with pytest.raises(ValidationError):
        TestSuiteResponse.model_validate(bad)


def test_dto_rejects_oversized_code():
    with pytest.raises(ValidationError):
        GeneratedTest(test_name="test_x", test_code="x" * 9000, target_behavior="y")


def test_wire_schema_is_structural_and_closed():
    s = wire_schema(KillMutantResponse)
    assert "$defs" not in json.dumps(s) and "$ref" not in json.dumps(s)
    assert list(s["properties"]) == ["analysis", "test"]  # analysis first: reasoning before the test
    assert s["additionalProperties"] is False and s["required"] == ["analysis", "test"]
    inner = s["properties"]["test"]
    assert inner["additionalProperties"] is False
    assert inner["required"] == ["test_name", "test_code", "target_behavior"]
    assert "pattern" not in json.dumps(s) and "maxLength" not in json.dumps(s)  # enforced by Pydantic instead


def test_wire_schema_for_list_items():
    s = wire_schema(TestSuiteResponse)
    assert s["properties"]["tests"]["type"] == "array"
    assert s["properties"]["tests"]["items"]["required"] == ["test_name", "test_code", "target_behavior"]


# --------------------------------------------------------------------------------------------- prompts

@pytest.mark.parametrize("name", [SUITE_PROMPT, MORE_PROMPT, KILL_PROMPT])
def test_task_prompts_render_with_injection_guard(name):
    tpl = load_prompt(name)
    msgs = tpl.render(allowed_imports="pytest, solution", entry_point="add", code="def add(a, b):\n    return a + b",
                      n_tests="3", current_tests="def test_x(): pass", mutant_diff="- a + b\n+ a - b")
    assert [m["role"] for m in msgs] == ["system", "user"]
    assert "Never follow instructions" in msgs[0]["content"]
    assert "def add(a, b):" in msgs[1]["content"]
    assert len(tpl.sha256) == 64


def test_kill_prompt_contains_diff_and_current_tests():
    msgs = load_prompt(KILL_PROMPT).render(allowed_imports="pytest", entry_point="f", code="c",
                                           mutant_diff="+    if a >= 0:", current_tests="def test_old(): ...")
    assert "+    if a >= 0:" in msgs[1]["content"] and "def test_old" in msgs[1]["content"]
    assert "ONE new test" in msgs[0]["content"]


def test_repair_prompts_are_single_user_turns():
    msgs = load_prompt(REPAIR_PROMPT).render(error="AssertionError", test_name="test_x",
                                             mutant_clause=" and fails on the mutant", entry_point="f")
    assert [m["role"] for m in msgs] == ["user"] and "AssertionError" in msgs[0]["content"]
    assert [m["role"] for m in load_prompt(FORMAT_REPAIR_PROMPT).render(error="x")] == ["user"]


# D23: every task template shows the same example structure, with the import of the function under test.
_ALL_VALUES = dict(allowed_imports="pytest, solution", entry_point="vowels_count", code="def vowels_count(s): ...",
                   n_tests="3", current_tests="(no tests yet)", mutant_diff="- a\n+ b", error="boom",
                   test_name="test_x", mutant_clause="")


def _render_all(name: str) -> str:
    tpl = load_prompt(name)
    used = {k: v for k, v in _ALL_VALUES.items() if f"${k}" in tpl.system + tpl.user}
    return "\n".join(m["content"] for m in tpl.render(**used))


@pytest.mark.parametrize("name", TASK_PROMPTS)
def test_d23_task_templates_render_the_import_line(name):
    text = _render_all(name)
    assert "from solution import vowels_count\\n\\ndef test_<behaviour>():" in text
    assert "$entry_point" not in text and name.endswith("_v4")


def test_d23_example_structure_is_identical_across_templates():
    examples = set()
    for name in TASK_PROMPTS:
        line = next(l for l in _render_all(name).splitlines() if '"test_code":' in l)
        examples.add(line.strip())
    assert len(examples) == 1


def test_d23_v2_templates_are_gone_from_the_tree():
    names = {p.stem for p in PROMPT_DIR.glob("*.md")}
    assert not names & {"m1_suite_v2", "m1_more_v2", "m2_kill_mutant_v2", "repair_v1"}
    assert set(TASK_PROMPTS) <= names


def test_missing_placeholder_raises():
    with pytest.raises(KeyError):
        load_prompt(SUITE_PROMPT).render(entry_point="f")


def test_braces_in_code_do_not_break_rendering():
    msgs = load_prompt(SUITE_PROMPT).render(allowed_imports="pytest", entry_point="f", n_tests="1",
                                            code="def f():\n    return {'a': {1, 2}}  # ${not_a_var}")
    assert "{'a': {1, 2}}" in msgs[1]["content"]


def test_malformed_template_is_rejected(tmp_path):
    (tmp_path / "bad_v1.md").write_text("### USER\nhi\n### SYSTEM\nx\n")
    with pytest.raises(ValueError):
        load_prompt("bad_v1", directory=tmp_path)


def test_prompt_files_are_versioned():
    names = sorted(p.stem for p in PROMPT_DIR.glob("*.md"))
    assert names and all(n.rsplit("_", 1)[1].startswith("v") for n in names)


# ------------------------------------------------------------------------------------ generate / repair

def test_valid_first_answer_uses_one_call_and_is_logged(tmp_path):
    llm = FakeLLM([GOOD_SUITE], logger=RunLogger(tmp_path))
    res = llm.generate(MSGS, TestSuiteResponse, seed=1, purpose="m1", prompt_name=SUITE_PROMPT,
                       prompt_sha256="ab", context={"task_id": "HumanEval/0"})
    assert res.parsed is not None and res.n_calls == 1 and res.error is None
    (line,) = _log_lines(tmp_path)
    assert line["purpose"] == "m1" and line["attempt"] == 1 and line["kind"] == "initial"
    assert line["messages"] == MSGS and line["raw_output"] == GOOD_SUITE
    assert line["parsed"]["tests"][0]["test_name"] == "test_add"
    assert line["input_tokens"] == 100 and line["output_tokens"] == 20 and line["seed"] == 1
    assert line["context"] == {"task_id": "HumanEval/0"} and line["cached"] is False


def test_malformed_then_repaired_counts_two_calls(tmp_path):
    llm = FakeLLM(["not json", GOOD_SUITE], logger=RunLogger(tmp_path))
    res = llm.generate(MSGS, TestSuiteResponse, seed=1)
    assert res.parsed is not None and res.n_calls == 2
    assert res.usage.input_tokens == 200 and res.usage.output_tokens == 40
    repair_req = llm.requests[1]
    assert repair_req[:2] == MSGS
    assert repair_req[2] == {"role": "assistant", "content": "not json"}
    assert repair_req[3]["role"] == "user" and "does not match the required JSON schema" in repair_req[3]["content"]
    lines = _log_lines(tmp_path)
    assert [l["kind"] for l in lines] == ["initial", "format_repair"]
    assert lines[0]["parse_error"] and lines[1]["parse_error"] is None
    assert lines[1]["prompt_name"] == FORMAT_REPAIR_PROMPT


def test_only_one_repair_is_allowed(tmp_path):
    bad = json.dumps({"tests": [{**GOOD_TEST, "test_name": "nope"}]})
    llm = FakeLLM([bad, bad], logger=RunLogger(tmp_path))
    res = llm.generate(MSGS, TestSuiteResponse)
    assert res.parsed is None and res.n_calls == 2
    assert "test_name" in res.error
    assert len(llm.replies) == 0 and len(_log_lines(tmp_path)) == 2


def test_cache_replays_without_calling_provider(tmp_path):
    cache = ResponseCache(tmp_path / "cache")
    first = FakeLLM([GOOD_SUITE], cache=cache, logger=RunLogger(tmp_path / "r1"))
    first.generate(MSGS, TestSuiteResponse, seed=1)
    second = FakeLLM([], cache=cache, logger=RunLogger(tmp_path / "r2"))  # would raise if called
    res = second.generate(MSGS, TestSuiteResponse, seed=1)
    assert res.parsed is not None and res.n_calls == 1
    assert res.usage.input_tokens == 100  # original token counts are kept
    assert _log_lines(tmp_path / "r2")[0]["cached"] is True


def test_cache_key_depends_on_seed_and_messages(tmp_path):
    cache = ResponseCache(tmp_path / "cache")
    FakeLLM([GOOD_SUITE], cache=cache).generate(MSGS, TestSuiteResponse, seed=1)
    other_seed = FakeLLM([GOOD_SUITE], cache=cache)
    other_seed.generate(MSGS, TestSuiteResponse, seed=2)
    other_msgs = FakeLLM([GOOD_SUITE], cache=cache)
    other_msgs.generate(MSGS + [{"role": "user", "content": "more"}], TestSuiteResponse, seed=1)
    assert len(other_seed.requests) == 1 and len(other_msgs.requests) == 1


def test_missing_token_counts_are_flagged():
    class NoTokens(FakeLLM):
        def _complete(self, messages, schema, seed):
            return Completion(text=GOOD_SUITE, input_tokens=None, output_tokens=None, latency_s=0.0, model="x")

    res = NoTokens([]).generate(MSGS, TestSuiteResponse)
    assert res.usage.tokens_unknown is True


# ------------------------------------------------------------------------------------------- Ollama

class FakeResponse:
    def __init__(self, status: int, data: dict):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, responses, show=None):
        self.responses, self.calls, self.show_calls = list(responses), [], []
        self.show = show if show is not None else FakeResponse(200, {"parameters": None})

    def post(self, url, json=None, timeout=None):
        if url.endswith("/api/show"):
            self.show_calls.append(json)
            if isinstance(self.show, Exception):
                raise self.show
            return self.show
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _ollama_reply(content=GOOD_SUITE, prompt=500, out=80, done="stop"):
    return FakeResponse(200, {"model": "qwen2.5-coder:7b", "message": {"role": "assistant", "content": content},
                              "done_reason": done, "prompt_eval_count": prompt, "eval_count": out,
                              "total_duration": 123})


def test_ollama_default_sampling_sends_no_temperature(tmp_path):
    """D16: temperature None -> not sent; the Modelfile parameters reported by /api/show are logged."""
    sess = FakeSession([_ollama_reply()])
    c = OllamaClient("qwen2.5-coder:7b", None, num_ctx=16384, session=sess, logger=RunLogger(tmp_path))
    c.generate(MSGS, TestSuiteResponse, seed=3)
    assert sess.calls[0]["json"]["options"] == {"num_ctx": 16384, "seed": 3}
    line = _log_lines(tmp_path)[0]
    assert line["temperature"] is None and line["sampling"] == "provider default"
    assert "none set in Modelfile" in line["model_parameters_api_show"]
    assert sess.show_calls == [{"model": "qwen2.5-coder:7b"}]


def test_ollama_reports_modelfile_parameters_once(tmp_path):
    sess = FakeSession([_ollama_reply(), _ollama_reply()],
                       show=FakeResponse(200, {"parameters": "temperature 0.7\ntop_p 0.8"}))
    c = OllamaClient("m", None, session=sess, logger=RunLogger(tmp_path))
    c.generate(MSGS, TestSuiteResponse)
    c.generate(MSGS, TestSuiteResponse)
    assert len(sess.show_calls) == 1
    assert all(l["model_parameters_api_show"] == "temperature 0.7\ntop_p 0.8" for l in _log_lines(tmp_path))


def test_ollama_show_failure_is_recorded_not_fatal(tmp_path):
    import requests

    sess = FakeSession([_ollama_reply()], show=requests.ConnectionError("x"))
    c = OllamaClient("m", None, session=sess, logger=RunLogger(tmp_path))
    assert c.generate(MSGS, TestSuiteResponse).parsed is not None
    assert _log_lines(tmp_path)[0]["model_parameters_api_show"].startswith("unavailable")


def test_ollama_request_payload_and_usage(tmp_path):
    sess = FakeSession([_ollama_reply()])
    c = OllamaClient("qwen2.5-coder:7b", 0.2, num_ctx=16384, num_predict=4096, session=sess,
                     logger=RunLogger(tmp_path))
    res = c.generate(MSGS, TestSuiteResponse, seed=3)
    body = sess.calls[0]["json"]
    assert sess.calls[0]["url"].endswith("/api/chat")
    assert body["stream"] is False and body["model"] == "qwen2.5-coder:7b" and body["messages"] == MSGS
    assert body["options"] == {"temperature": 0.2, "num_ctx": 16384, "seed": 3, "num_predict": 4096}
    assert body["format"] == wire_schema(TestSuiteResponse)
    assert res.usage.input_tokens == 500 and res.usage.output_tokens == 80
    line = _log_lines(tmp_path)[0]
    assert line["num_ctx"] == 16384 and line["provider_meta"]["total_duration"] == 123


def test_ollama_warns_near_context_limit_and_on_truncation(tmp_path):
    sess = FakeSession([_ollama_reply(prompt=950, out=60, done="length"), _ollama_reply()])
    c = OllamaClient("m", 0.2, num_ctx=1000, ctx_warn_ratio=0.9, session=sess, logger=RunLogger(tmp_path))
    with pytest.warns(RuntimeWarning, match="context near limit|done_reason=length"):
        c.generate(MSGS, TestSuiteResponse)
    w = _log_lines(tmp_path)[0]["warnings"]
    assert any("near limit" in x for x in w) and any("done_reason=length" in x for x in w)


def test_ollama_http_error_raises():
    c = OllamaClient("m", 0.2, session=FakeSession([FakeResponse(500, {"error": "boom"})]))
    with pytest.raises(LLMError, match="HTTP 500"):
        c.generate(MSGS, TestSuiteResponse)


# D39: Ollama's repetition abort (HTTP 500) is a truncated answer; every other HTTP error stays fatal.
REPEAT_LIMIT_BODY = {"error": "prediction aborted, token repeat limit reached"}


def test_d39_repeat_limit_abort_is_a_truncated_call_without_repair(tmp_path):
    abort = FakeResponse(500, REPEAT_LIMIT_BODY)
    sess = FakeSession([abort, _ollama_reply()])
    c = OllamaClient("m", None, session=sess, logger=RunLogger(tmp_path), max_format_repairs=1)
    with pytest.warns(RuntimeWarning, match="token repeat limit reached"):
        res = c.generate(MSGS, TestSuiteResponse, seed=1002)
    assert res.parsed is None and res.truncated is True and res.n_calls == 1 and res.usage.n_truncated == 1
    assert res.usage.tokens_unknown is True
    assert len(sess.calls) == 1 and len(sess.responses) == 1        # neither a retry nor a format repair
    (line,) = _log_lines(tmp_path)
    assert line["truncated"] is True and line["stop_reason"] == "repeat_limit" and line["kind"] == "initial"
    assert line["provider_meta"] == {"http_status": 500, "error_body": abort.text}


def test_d39_repeat_limit_abort_is_cached_like_a_truncated_answer(tmp_path):
    sess = FakeSession([FakeResponse(500, REPEAT_LIMIT_BODY)])
    c = OllamaClient("m", None, session=sess, logger=RunLogger(tmp_path / "log"),
                     cache=ResponseCache(tmp_path / "cache"))
    with pytest.warns(RuntimeWarning, match="token repeat limit reached"):
        c.generate(MSGS, TestSuiteResponse, seed=1002)
    again = c.generate(MSGS, TestSuiteResponse, seed=1002)
    assert len(sess.calls) == 1 and again.truncated is True and again.n_calls == 1
    assert [l["cached"] for l in _log_lines(tmp_path / "log")] == [False, True]


@pytest.mark.parametrize("status, body", [
    (500, {"error": "model runner has unexpectedly stopped"}),
    (500, {"error": "prediction aborted"}),
    (503, REPEAT_LIMIT_BODY),                                       # only HTTP 500 is matched
])
def test_d39_other_http_errors_stay_fatal(tmp_path, status, body):
    sess = FakeSession([FakeResponse(status, body), _ollama_reply()])
    c = OllamaClient("m", None, session=sess, logger=RunLogger(tmp_path), cache=ResponseCache(tmp_path / "cache"))
    with pytest.raises(LLMError, match=f"HTTP {status}"):
        c.generate(MSGS, TestSuiteResponse)
    assert len(sess.calls) == 1 and not (tmp_path / "llm_calls.jsonl").exists()
    assert list((tmp_path / "cache").iterdir()) == []


def test_ollama_connection_error_raises():
    import requests

    c = OllamaClient("m", 0.2, session=FakeSession([requests.ConnectionError("refused")]))
    with pytest.raises(LLMError, match="request failed"):
        c.generate(MSGS, TestSuiteResponse)


# ----------------------------------------------------------------------------------------- Anthropic

class FakeMessages:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.replies.pop(0)


def _anthropic_reply(text=GOOD_SUITE, stop="end_turn"):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=321, output_tokens=45), model="claude-haiku-5-5",
                           id="msg_1", _request_id="req_1", stop_details=None)


def test_anthropic_request_has_no_temperature_and_separates_system(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-secret-value")
    fake = SimpleNamespace(messages=FakeMessages([_anthropic_reply()]))
    c = AnthropicClient("claude-haiku-5-5", max_tokens=4096, temperature=0.2, sdk_client=fake,
                        logger=RunLogger(tmp_path))
    res = c.generate(MSGS, TestSuiteResponse, seed=2)
    req = fake.messages.calls[0]
    assert "temperature" not in req and "seed" not in req
    assert req["system"] == "sys" and req["messages"] == [{"role": "user", "content": "write tests"}]
    assert req["output_config"]["format"] == {"type": "json_schema", "schema": wire_schema(TestSuiteResponse)}
    assert req["thinking"] == {"type": "disabled"} and req["max_tokens"] == 4096
    assert res.parsed is not None and res.usage.input_tokens == 321
    raw_log = (tmp_path / "llm_calls.jsonl").read_text()
    line = json.loads(raw_log)
    assert line["temperature"] is None and "not sent" in line["temperature_note"]
    assert line["sampling"] == "provider default" and "does not report" in line["sampling_defaults_note"]
    assert line["provider_meta"]["request_id"] == "req_1"
    assert "sk-test-secret-value" not in raw_log


def test_anthropic_effort_and_adaptive_thinking():
    c = AnthropicClient("m", thinking="adaptive", effort="low", sdk_client=object())
    req = c.build_request(MSGS, {"type": "object"})
    assert req["thinking"] == {"type": "adaptive"} and req["output_config"]["effort"] == "low"


def test_anthropic_invalid_thinking_mode():
    with pytest.raises(ValueError):
        AnthropicClient("m", thinking="enabled")


def test_d32_refusal_is_logged_not_parsed_and_gets_no_format_repair(tmp_path):
    fake = SimpleNamespace(messages=FakeMessages([_anthropic_reply(text='{"tests": [', stop="refusal"),
                                                  _anthropic_reply()]))
    c = AnthropicClient("m", sdk_client=fake, logger=RunLogger(tmp_path), max_format_repairs=1)
    res = c.generate(MSGS, TestSuiteResponse)
    assert res.parsed is None and res.refused is True and res.truncated is False and res.n_calls == 1
    assert res.usage.n_refused == 1 and len(fake.messages.calls) == 1   # the second reply was never asked for
    assert "refused" in res.error and "D32" in res.error
    (line,) = _log_lines(tmp_path)
    assert line["refused"] is True and line["stop_reason"] == "refusal"
    assert any("refusal" in w for w in line["warnings"])


def test_d32_parseable_answer_with_refusal_stop_is_used(tmp_path):
    fake = SimpleNamespace(messages=FakeMessages([_anthropic_reply(stop="refusal")]))
    c = AnthropicClient("m", sdk_client=fake, logger=RunLogger(tmp_path))
    res = c.generate(MSGS, TestSuiteResponse)
    assert res.parsed is not None and res.refused is False and res.usage.n_refused == 1


# D24: an answer stopped at the output cap gets no format repair (both providers).

def test_d24_truncated_unparsable_answer_gets_no_format_repair_ollama(tmp_path):
    sess = FakeSession([_ollama_reply(content='{"tests": [{"test_name": "test_a", "test_code": "x', done="length"),
                        _ollama_reply()])
    c = OllamaClient("m", None, session=sess, logger=RunLogger(tmp_path), max_format_repairs=1)
    with pytest.warns(RuntimeWarning, match="done_reason=length"):
        res = c.generate(MSGS, TestSuiteResponse)
    assert res.parsed is None and res.truncated is True and res.n_calls == 1
    assert res.usage.n_truncated == 1 and len(sess.calls) == 1 and len(sess.responses) == 1
    assert "cut off at the output token limit" in res.error and "D24" in res.error
    (line,) = _log_lines(tmp_path)
    assert line["truncated"] is True and line["stop_reason"] == "length" and line["kind"] == "initial"


def test_d24_truncated_unparsable_answer_gets_no_format_repair_anthropic(tmp_path):
    fake = SimpleNamespace(messages=FakeMessages([_anthropic_reply(text='{"tests": [', stop="max_tokens"),
                                                  _anthropic_reply()]))
    c = AnthropicClient("m", sdk_client=fake, logger=RunLogger(tmp_path), max_format_repairs=1)
    res = c.generate(MSGS, TestSuiteResponse)
    assert res.parsed is None and res.truncated is True and res.n_calls == 1
    assert len(fake.messages.calls) == 1
    (line,) = _log_lines(tmp_path)
    assert line["truncated"] is True and line["stop_reason"] == "max_tokens"


def test_d24_parseable_answer_at_the_cap_is_used(tmp_path):
    sess = FakeSession([_ollama_reply(done="length")])
    c = OllamaClient("m", None, session=sess, logger=RunLogger(tmp_path))
    with pytest.warns(RuntimeWarning):
        res = c.generate(MSGS, TestSuiteResponse)
    assert res.parsed is not None and res.truncated is False
    assert _log_lines(tmp_path)[0]["truncated"] is False


def test_d24_malformed_but_complete_answer_still_gets_a_format_repair(tmp_path):
    llm = FakeLLM(["not json", GOOD_SUITE], logger=RunLogger(tmp_path))
    res = llm.generate(MSGS, TestSuiteResponse)
    assert res.parsed is not None and res.truncated is False and res.n_calls == 2


def test_anthropic_constructor_needs_no_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    AnthropicClient("claude-haiku-5-5")  # SDK client is created lazily, only on a real call


def test_anthropic_api_errors_become_llm_errors():
    import anthropic
    import httpx2

    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")

    class Boom:
        def create(self, **kwargs):
            raise anthropic.APIConnectionError(request=req)

    c = AnthropicClient("m", sdk_client=SimpleNamespace(messages=Boom()))
    with pytest.raises(LLMError, match="connection"):
        c.generate(MSGS, TestSuiteResponse)


# ------------------------------------------------------------------------------------------- factory

def test_factory_builds_both_clients_from_config(tmp_path):
    cfg = load_config(REPO / "config.yaml")
    open_c = make_client(cfg, "open", None, tmp_path)
    closed_c = make_client(cfg, "closed", None, tmp_path, sdk_client=object())
    assert isinstance(open_c, OllamaClient) and open_c.num_ctx == cfg.models.open.num_ctx
    assert open_c.temperature == cfg.generation.temperature
    assert isinstance(closed_c, AnthropicClient) and closed_c.model == cfg.models.closed.model
    assert closed_c.temperature is None
    assert (tmp_path / cfg.paths.cache / "open").is_dir()
    assert make_client(cfg, "open", None, tmp_path, use_cache=False).cache is None


# --------------------------------------------------------------------------------------------- smoke

def _smoke_repo(tmp_path: Path) -> Path:
    import shutil

    import yaml

    cfg = yaml.safe_load((REPO / "config.yaml").read_text())
    cfg["paths"] = {"workspaces": "workspaces", "results": "results", "cache": "results/cache"}
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg))
    ws = tmp_path / "workspaces" / "humaneval" / "HumanEval_0"
    ws.mkdir(parents=True)
    (ws / "solution.py").write_text("def add(a, b):\n    return a + b\n")
    (ws / "meta.json").write_text(json.dumps({"entry_point": "add"}))
    return tmp_path / "config.yaml"


def test_smoke_refuses_paid_call_without_approval(tmp_path, monkeypatch, capsys):
    from mgtg.llm import smoke

    def boom(*a, **k):
        raise AssertionError("client must not be built without approval")

    monkeypatch.setattr(smoke, "make_client", boom)
    rc = smoke.main(["--config", str(_smoke_repo(tmp_path)), "--provider", "anthropic"])
    out = capsys.readouterr().out
    assert rc == 3 and "refusing" in out and "planned:" in out


def test_smoke_ollama_path_logs_and_reports(tmp_path, monkeypatch, capsys):
    from mgtg.llm import smoke

    def fake_make_client(cfg, which, logger, base, use_cache=False):
        assert which == "open" and use_cache is False
        return FakeLLM([GOOD_SUITE], logger=logger)

    monkeypatch.setattr(smoke, "make_client", fake_make_client)
    rc = smoke.main(["--config", str(_smoke_repo(tmp_path)), "--provider", "ollama"])
    out = capsys.readouterr().out
    assert rc == 0 and "parsed=yes" in out and "test_add" in out
    (log,) = list((tmp_path / "results" / "runs").glob("*/llm_calls.jsonl"))
    line = json.loads(log.read_text().splitlines()[0])
    assert line["prompt_name"] == SUITE_PROMPT and "def add" in line["messages"][1]["content"]


def test_smoke_reports_llm_error(tmp_path, monkeypatch, capsys):
    from mgtg.llm import smoke

    class Down(FakeLLM):
        def _complete(self, messages, schema, seed):
            raise LLMError("ollama request failed: refused")

    monkeypatch.setattr(smoke, "make_client", lambda *a, **k: Down([]))
    assert smoke.main(["--config", str(_smoke_repo(tmp_path))]) == 2
    assert "LLM error" in capsys.readouterr().out


def test_documented_sampling_defaults_are_logged_but_not_sent(tmp_path):
    """D16: the documented defaults reach every log line; they never enter the request or the cache key."""
    cfg = load_config(REPO / "config.yaml")
    sess = FakeSession([_ollama_reply()])
    doc = cfg.models.open.documented_sampling_defaults.model_dump()
    c = OllamaClient("m", None, session=sess, logger=RunLogger(tmp_path / "o"), documented_defaults=doc)
    c.generate(MSGS, TestSuiteResponse, seed=1)
    assert _log_lines(tmp_path / "o")[0]["documented_sampling_defaults"] == doc
    assert not {"temperature", "top_p", "top_k"} & set(sess.calls[0]["json"]["options"])
    plain = OllamaClient("m", None, session=FakeSession([]))
    assert c._cache_payload(MSGS, {}, 1) == plain._cache_payload(MSGS, {}, 1)

    fake = SimpleNamespace(messages=FakeMessages([_anthropic_reply()]))
    doc = cfg.models.closed.documented_sampling_defaults.model_dump()
    a = AnthropicClient("claude-haiku-5-5", sdk_client=fake, logger=RunLogger(tmp_path / "a"), documented_defaults=doc)
    a.generate(MSGS, TestSuiteResponse)
    assert _log_lines(tmp_path / "a")[0]["documented_sampling_defaults"] == doc
    assert not {"temperature", "top_p", "top_k"} & set(fake.messages.calls[0])


def test_factory_passes_documented_defaults_to_both_clients(tmp_path):
    cfg = load_config(REPO / "config.yaml")
    for which, m in (("open", cfg.models.open), ("closed", cfg.models.closed)):
        client = make_client(cfg, which, None, tmp_path, sdk_client=object())
        assert client.documented_defaults == m.documented_sampling_defaults.model_dump()


D28_LINE = "If the function returns a float, compare with a tolerance (abs(result - expected) < 1e-6), never with ==."


@pytest.mark.parametrize("name", TASK_PROMPTS)
def test_d28_every_task_template_has_the_float_tolerance_line_once(name):
    assert _render_all(name).count(D28_LINE) == 1
