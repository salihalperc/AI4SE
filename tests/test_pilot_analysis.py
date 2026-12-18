"""Tests for the pilot analysis (mgtg.analysis.pilot_analysis): pure helpers, plus one build on a toy pilot
directory with a real mutmut diff regeneration (no LLM, no test runs)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mgtg.analysis import pilot_analysis as pa

SOLUTION = "def add_if_pos(a, b):\n    if a > 0:\n        return a + b\n    return b\n"


# ----------------------------------------------------------------------------------- pure helpers

def test_short_id_and_sort_key():
    assert pa.short_id("solution.x_find_zero__mutmut_15") == "find_zero#15"
    assert pa.short_id("something_else") == "something_else"
    names = ["solution.x_f__mutmut_10", "solution.x_f__mutmut_2"]
    assert sorted(names, key=pa._mutant_sort_key) == ["solution.x_f__mutmut_2", "solution.x_f__mutmut_10"]


def test_short_change_isolates_the_changed_fragment():
    diff = "--- solution.py\n+++ solution.py\n@@ -1 +1 @@\n-    while x * y > 0:\n+    while x * y > 1:\n"
    line, change = pa.short_change(diff)
    assert line == "while x * y > 0:"
    assert change == "0: → 1:"
    assert pa.short_change("") == ("", "(no diff)")


def test_changed_lines_ignores_file_headers():
    old, new = pa.changed_lines("--- a\n+++ b\n-x = 1\n+x = 2\n y\n")
    assert old == ["x = 1"] and new == ["x = 2"]


@pytest.mark.parametrize("status,reason,expected", [
    ("accepted", "", "valid (accepted)"),
    ("missed_target", "passed on the mutant", "valid, missed target"),
    ("rejected_static", "line 1: [syntax] unexpected character after line continuation character",
     "static: syntax (literal \\n in code)"),
    ("rejected_static", "line 1: [top_level] Assert statement at module level", "static: assert at module level"),
    ("rejected_static", "line 6: [structure] second test function", "static: structure"),
    ("original_failed", "t: NameError: name 'f' is not defined", "fails on original: NameError (missing import)"),
    ("original_failed", "t: assert 1 == 0", "fails on original: wrong expected value"),
    ("original_failed", "t: AssertionError: assert 3 == 2", "fails on original: wrong expected value"),
    ("original_failed", "t: OverflowError: math range error", "fails on original: OverflowError"),
    ("original_failed", "something odd", "fails on original: other"),
    ("original_timeout", "did not finish", "timeout on original"),
    ("no_parse", "the answer was cut off at the output token limit", "no parse (output cut at token cap)"),
    ("no_parse", "invalid JSON", "no parse"),
])
def test_reason_category(status, reason, expected):
    assert pa.reason_category(status, reason) == expected


def test_decode_json_string_prefix_complete_and_truncated():
    raw = '{"test": {"test_code": "def t():\\n    assert f(\\"a\\") == 1\\u0021", "x": 1}}'
    text, complete = pa.decode_json_string_prefix(raw, "test_code")
    assert complete and text == 'def t():\n    assert f("a") == 1!'
    text, complete = pa.decode_json_string_prefix('{"test_code": "a\\nb\\', "test_code")
    assert not complete and text == "a\nb"
    assert pa.decode_json_string_prefix("{}", "test_code") == (None, False)


def test_degeneration_labels():
    growing = "def t():\n" + "\n".join(f"    assert f('{'ab' * i}') == {i}" for i in range(1, 30))
    assert pa.degeneration_stats(growing)["label"].startswith("growing asserts")
    cycle = "def t():\n" + "\n".join(f"    assert f({i % 3}) != 0" for i in range(50))
    st = pa.degeneration_stats(cycle)
    assert st["label"].startswith("repeating asserts") and st["asserts_total"] == 50
    comments = "\n".join(f"# line {i % 4}" for i in range(50))
    assert pa.degeneration_stats(comments)["label"] == "repeating comment lines"
    assert pa.degeneration_stats("def t():\n    x = 1\n    assert x")["label"] == "other"


def test_consistency_flags_accepted_test_whose_target_survives():
    m2 = {"final": {"mutant_status": {"m1": "killed", "m2": "survived", "m3": "survived"}},
          "test_records": [
              {"seq": 1, "target_mutant": None, "status": "accepted"},
              {"seq": 2, "target_mutant": "m1", "status": "accepted"},
              {"seq": 3, "target_mutant": "m2", "status": "accepted"},
              {"seq": 4, "target_mutant": "m3", "status": "accepted_missed_target"}]}
    rows = pa.consistency_rows(m2)
    assert [r["seq"] for r in rows] == [2, 3, 4]
    assert [r["mismatch"] for r in rows] == [False, True, False]


def test_m2_trajectory_assigns_round_picks_to_the_next_measurement():
    m2 = {"rounds": [
        {"round": 1, "calls_used_before": 1, "n_tests": 2, "n_mutants": 10, "n_survivors": 4, "picks": ["a", "b"],
         "skipped_already_killed": []},
        {"round": 2, "calls_used_before": 4, "n_tests": 3, "n_mutants": 10, "n_survivors": 2, "picks": []}],
        "final": {"n_killed": 8, "n_mutants": 10}, "budget": {"calls_used": 4}, "suite_files": ["x", "y", "z"],
        "test_records": [{"target_mutant": "a", "status": "accepted"}, {"target_mutant": "b", "status": "rejected"}]}
    rows = pa.m2_trajectory(m2)
    assert [r["stage"] for r in rows] == ["initial suite", "after round 1", "final suite"]
    assert [r["killed"] for r in rows] == [6, 8, 8]
    assert rows[1]["picks"] == ["a", "b"] and rows[1]["outcomes"] == {"accepted": 1, "rejected": 1}
    assert rows[1]["round_calls"] == 3 and rows[2]["round_calls"] == 0


def test_m1_kept_by_call_is_cumulative():
    m1 = {"test_records": [{"call_seq": 1, "final_name": "a"}, {"call_seq": 1, "final_name": None},
                           {"call_seq": 3, "final_name": "b"}, {"call_seq": 5, "final_name": None}]}
    assert pa.m1_kept_by_call(m1) == [(1, 1), (3, 2), (5, 2)]


def test_latency_summary_and_clip():
    calls = [{"latency_s": 2.0, "output_tokens": 10, "provider_meta": {"eval_duration": 1_000_000_000}},
             {"latency_s": 4.0, "output_tokens": 30, "provider_meta": {}}]
    s = pa.latency_summary(calls)
    assert s["n"] == 2 and s["mean"] == 3.0 and s["tok_per_s"] == 10.0
    assert pa.latency_summary([]) == {"n": 0}
    assert pa.clip("x" * 5, 3) == "xxx …[+2 chars]" and pa.clip("ab", 3) == "ab"


# ------------------------------------------------------------------------------- toy end-to-end

def _record(seq, origin, call_seq, status, target=None, attempts=None, name=None):
    attempts = attempts or [{"attempt": 0, "test_name": name or f"t{seq}", "status": status, "reason": ""}]
    valid = status in ("accepted", "accepted_missed_target")
    return {"seq": seq, "origin": origin, "call_seq": call_seq, "target_mutant": target, "status": status,
            "final_name": (name or f"t{seq}") if valid else None, "n_repairs": len(attempts) - 1,
            "first_attempt_valid": attempts[0]["status"] in ("accepted", "missed_target"), "final_valid": valid,
            "attempts": attempts}


def _call(seq, purpose, latency, out_tokens, stop="stop", kind="initial", target=None, raw="{}", user=""):
    return {"purpose": purpose, "kind": kind, "stop_reason": stop, "latency_s": latency, "output_tokens": out_tokens,
            "cached": False, "seed": 1000 + seq, "raw_output": raw, "messages": [{"role": "user", "content": user}],
            "provider_meta": {"eval_duration": int(latency * 1e9)},
            "context": {"call_seq": seq, "target_mutant": target}}


def _toy_pilot(tmp_path: Path) -> tuple[Path, Path, Path, list[str]]:
    ws_root = tmp_path / "workspaces" / "humaneval"
    (ws_root / "HumanEval_32").mkdir(parents=True)
    sol = ws_root / "HumanEval_32" / "solution.py"
    sol.write_text(SOLUTION)
    diffs = pa.regenerate_diffs(sol)
    names = sorted(diffs, key=pa._mutant_sort_key)
    assert len(names) >= 3

    out = tmp_path / "results" / "pilot"
    (out / "cells").mkdir(parents=True)
    (out / "selection.json").write_text(json.dumps({"chosen": ["HumanEval_32"]}))
    (out / "manifest.json").write_text(json.dumps({"runs": [{"run_id": "r1"}]}))
    status = {n: "killed" for n in names}
    m0 = {"method": "M0", "cut_id": "HumanEval/32", "final": {"mutant_status": {**status, names[0]: "survived"},
                                                             "n_killed": len(names) - 1, "n_mutants": len(names)}}
    m1_status = {**status, names[0]: "survived", names[1]: "survived"}
    m2_status = {**status, names[0]: "survived", names[1]: "timeout"}
    initial = [_record(1, "initial", 1, "accepted", name="test_a")]
    m1 = {"method": "M1", "cut_id": "HumanEval/32", "cell": "m1_open_s1", "log_dir": "logs/m1",
          "llm": {"calls": 2}, "budget": {"calls_used": 2},
          "final": {"mutant_status": m1_status, "n_killed": len(names) - 2, "n_mutants": len(names)},
          "test_records": initial + [_record(2, "more", 2, "rejected", attempts=[
              {"attempt": 0, "test_name": "t2", "status": "original_failed",
               "reason": "t2: NameError: name 'add_if_pos' is not defined"}])]}
    m2 = {"method": "M2", "cut_id": "HumanEval/32", "cell": "m2_open_s1", "log_dir": "logs/m2",
          "llm": {"calls": 3}, "budget": {"B": 3, "calls_used": 3}, "stop_reason": "budget_exhausted",
          "suite_files": ["a", "b"], "targeted": {names[1]: 1, names[2]: 1},
          "final": {"mutant_status": m2_status, "n_killed": len(names) - 1, "n_mutants": len(names)},
          "rounds": [{"round": 1, "calls_used_before": 1, "n_tests": 1, "n_mutants": len(names), "n_survivors": 2,
                      "picks": [names[1], names[2]], "skipped_already_killed": []}],
          "test_records": initial + [_record(2, "kill", 2, "accepted", target=names[1], name="test_kill"),
                                     _record(3, "kill", 3, "rejected", target=names[2], attempts=[
                                         {"attempt": 0, "test_name": "", "status": "no_parse",
                                          "reason": "cut off at the output token limit"}])]}
    for name, cell in (("M0", m0), ("M1", m1), ("M2", m2)):
        (out / "cells" / f"HumanEval_32__{name}.json").write_text(json.dumps(cell))
    for label in ("m1_open_s1", "m2_open_s1"):
        d = out / "suites" / "HumanEval_32" / label
        d.mkdir(parents=True)
        (d / "test_a.py").write_text("from solution import add_if_pos\n")

    raw_runaway = '{"test": {"test_code": "def t():\\n' + "".join(
        f"    assert add_if_pos({'1' * i}, 0) == {'1' * i}\\n" for i in range(1, 45))
    logs = {"logs/m1": [_call(1, "initial_suite", 30.0, 300), _call(2, "more_suite", 40.0, 350)],
            "logs/m2": [_call(1, "initial_suite", 30.0, 300),
                        _call(2, "kill_mutant", 10.0, 100, target=names[1],
                              user=f"x\n<mutant_diff>\n{diffs[names[1]]}</mutant_diff>\n"),
                        _call(3, "kill_mutant", 200.0, 2048, stop="length", target=names[2], raw=raw_runaway)]}
    for rel, calls in logs.items():
        (tmp_path / rel).mkdir(parents=True)
        (tmp_path / rel / "llm_calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    return tmp_path, out, ws_root, names


def test_build_on_toy_pilot(tmp_path):
    base, out, ws_root, names = _toy_pilot(tmp_path)
    text = pa.build(base, out, ws_root)
    n = len(names)
    assert "Diff check: 3 of 3 checks passed" in text          # 2 id-set checks + 1 prompt diff
    assert f"{pa.short_id(names[0])} |" in text and "⚠" in text  # survives all three
    assert f"| initial suite | 1 | — | 1 | {n - 2}/{n} = {(n - 2) / n:.3f} |" in text
    assert "Accepted kill tests: 1. Mismatches: 0." in text
    assert "| HumanEval/32 | yes | same 1 initial test records, 1 kept files byte-identical |" in text
    assert "fails on original: NameError (missing import)" in text
    assert "**1** requests from 1 call sequence numbers" in text
    assert "growing asserts (each assert longer than the previous)" in text
    assert "## 6. HumanEval/32" in text and "```diff" in text
    assert "## 5b. Truncated calls and unfilled template placeholders" in text
    assert "| M2 | kill_mutant | 2 | 1 |" in text and "generated tests with an unfilled placeholder 0 of" in text


def test_build_counts_anthropic_max_tokens_as_cap_hit(tmp_path):
    base, out, ws_root, _ = _toy_pilot(tmp_path)
    log = base / "logs" / "m2" / "llm_calls.jsonl"
    calls = [json.loads(l) for l in log.read_text().splitlines()]
    calls[2]["stop_reason"] = "max_tokens"   # Anthropic's name for the cap hit
    log.write_text("".join(json.dumps(c) + "\n" for c in calls))
    text = pa.build(base, out, ws_root)
    assert "**1** requests from 1 call sequence numbers" in text   # section 5 sees it, as 5b does
    assert "| M2 | kill_mutant | 2 | 1 |" in text
    latency = text.split("## Per-call latency")[1]
    assert "| M2 | excluding cap hits | 2 |" in latency          # 3 calls minus the cap hit


def test_build_reports_failed_diff_check_and_mismatch(tmp_path):
    base, out, ws_root, names = _toy_pilot(tmp_path)
    p = out / "cells" / "HumanEval_32__M2.json"
    m2 = json.loads(p.read_text())
    m2["final"]["mutant_status"][names[1]] = "survived"   # accepted test, target not killed -> mismatch
    p.write_text(json.dumps(m2))
    log = base / "logs" / "m2" / "llm_calls.jsonl"
    calls = [json.loads(l) for l in log.read_text().splitlines()]
    calls[1]["messages"][0]["content"] = "<mutant_diff>\n--- other\n</mutant_diff>"
    log.write_text("".join(json.dumps(c) + "\n" for c in calls))
    text = pa.build(base, out, ws_root)
    assert "**Failed checks:**" in text
    assert "Mismatches: 1." in text and "**MISMATCH**" in text


def test_main_writes_analysis_md(tmp_path, monkeypatch):
    base, out, ws_root, _ = _toy_pilot(tmp_path)
    cfg = (Path(__file__).resolve().parents[1] / "config.yaml").read_text()
    (base / "config.yaml").write_text(cfg)
    monkeypatch.setattr(pa, "load_config", lambda p: type("C", (), {"paths": type("P", (), {"workspaces": "workspaces"})})())
    assert pa.main(["--config", str(base / "config.yaml"), "--out", str(out)]) == 0
    assert (out / "analysis.md").read_text().startswith("# M5 pilot (pilot)")


def test_regenerate_diffs_raises_on_failure(tmp_path):
    sol = tmp_path / "solution.py"
    sol.write_text("def f(:\n")
    with pytest.raises(RuntimeError):
        pa.regenerate_diffs(sol, ["solution.x_f__mutmut_1"])


def test_generated_tests_and_placeholder_detection():
    t_ok = {"test_name": "test_a", "test_code": "from solution import f\n\ndef test_a():\n    assert f(1) == 2\n",
            "target_behavior": "x"}
    t_bad = {"test_name": "test_<behaviour>", "test_code": "assert f(<input>) == <expected>", "target_behavior": "x"}
    assert pa.generated_tests({"parsed": {"tests": [t_ok, t_bad]}}) == [t_ok, t_bad]
    assert pa.generated_tests({"parsed": {"analysis": "a", "test": t_ok}}) == [t_ok]
    assert pa.generated_tests({"parsed": t_ok}) == [t_ok]
    assert pa.generated_tests({"parsed": None}) == [] and pa.generated_tests({"parsed": {"x": 1}}) == []
    assert not pa.has_placeholder(t_ok) and pa.has_placeholder(t_bad)
    assert pa.has_placeholder({**t_ok, "test_code": "from solution import $entry_point"})
    assert pa.has_placeholder({**t_ok, "target_behavior": "<one sentence: which behaviour this test checks>"})
    assert not pa.has_placeholder({**t_ok, "test_code": "assert f('<b>') == 1"})   # ordinary HTML-like literal


def test_purpose_rows_count_truncation_caps_and_placeholders():
    bad = {"test_name": "test_<behaviour>", "test_code": "x", "target_behavior": "y"}
    good = {"test_name": "test_a", "test_code": "x", "target_behavior": "y"}
    calls = {"M2": [{"purpose": "kill_mutant", "kind": "initial", "stop_reason": "length", "parsed": None, "num_predict": 1024},
                    {"purpose": "kill_mutant", "kind": "initial", "stop_reason": "stop", "num_predict": 1024,
                     "parsed": {"analysis": "a", "test": bad}},
                    {"purpose": "repair_kill", "kind": "initial", "stop_reason": "max_tokens", "parsed": None, "max_tokens": 512},
                    {"purpose": "initial_suite", "kind": "initial", "stop_reason": "stop", "num_predict": 2048,
                     "parsed": {"tests": [good, bad]}}]}
    rows = {r["purpose"]: r for r in pa.purpose_rows(calls)}
    assert rows["kill_mutant"]["truncated"] == 1 and rows["kill_mutant"]["caps"] == [1024]
    assert rows["kill_mutant"]["tests"] == 1 and rows["kill_mutant"]["placeholder_tests"] == 1
    assert rows["repair_kill"]["truncated"] == 1 and rows["repair_kill"]["caps"] == [512]
    assert rows["initial_suite"]["tests"] == 2 and rows["initial_suite"]["placeholder_tests"] == 1


# ------------------------------------------------------------------- 7. kill attempts / 8. comparison

def _kill_fixture(tmp_path):
    diff = "--- solution.py\n+++ solution.py\n-x\n+y\n"
    rec = {"seq": 2, "origin": "kill", "call_seq": 2, "target_mutant": "solution.x_f__mutmut_3",
           "status": "accepted_missed_target", "final_name": "test_k", "file": "gen/r/m2/test_k.py", "n_repairs": 1,
           "first_attempt_valid": True, "final_valid": True, "first_attempt_kills_target": False,
           "attempts": [{"attempt": 0, "test_name": "test_k", "status": "missed_target", "reason": "passed on mutant"},
                        {"attempt": 1, "test_name": "test_k", "status": "original_failed", "reason": "assert 1 == 2"}]}
    m2 = {"final": {"mutant_status": {"solution.x_f__mutmut_3": "survived"}},
          "rounds": [{"round": 1, "picks": ["solution.x_f__mutmut_3"]}],
          "test_records": [{"seq": 1, "origin": "initial", "call_seq": 1, "target_mutant": None}, rec]}
    code0, code1 = "def test_k():\n    assert f(1) == 1\n", "def test_k():\n    assert f(1) == 2\n"
    calls = [
        {"purpose": "initial_suite", "kind": "initial", "context": {"call_seq": 1}},
        {"purpose": "kill_mutant", "kind": "initial", "context": {"call_seq": 2, "target_mutant": rec["target_mutant"]},
         "messages": [{"role": "user", "content": f"<mutant_diff>\n{diff}</mutant_diff>"}], "parsed": None,
         "stop_reason": "stop", "output_tokens": 9},
        {"purpose": "kill_mutant", "kind": "format_repair", "context": {"call_seq": 2},
         "messages": [{"role": "user", "content": "fix the format"}], "stop_reason": "stop", "output_tokens": 8,
         "parsed": {"analysis": "f(1) differs", "test": {"test_name": "test_k", "test_code": code0}}},
        {"purpose": "repair_kill", "kind": "initial", "context": {"call_seq": 3, "test_seq": 2, "repair": 1},
         "messages": [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"},
                      {"role": "user", "content": "rejected:\n<error>\npassed on mutant\n</error>\nFix"}],
         "parsed": {"test_name": "test_k", "test_code": code1}, "stop_reason": "stop", "output_tokens": 5},
        {"purpose": "kill_mutant", "kind": "initial", "context": {"call_seq": 4, "target_mutant": "solution.x_f__mutmut_4"}},
    ]
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_k.py").write_text(code0)
    return m2, calls, suite, diff


def test_kill_attempts_reconstructs_attempts_feedback_kept_version_and_next_call(tmp_path):
    m2, calls, suite, diff = _kill_fixture(tmp_path)
    [r] = pa.kill_attempts(m2, calls, suite)
    assert r["round"] == 1 and r["diff"] == diff and r["analysis"] == "f(1) differs"   # answer from the format repair
    assert [s["status"] for s in r["steps"]] == ["missed_target", "original_failed"]
    assert r["steps"][0]["feedback"] is None and r["steps"][1]["feedback"] == "passed on mutant"
    assert r["steps"][1]["call_seq"] == 3 and "== 2" in r["steps"][1]["test_code"]
    assert r["kept_attempt"] == 0 and r["target_final"] == "survived"
    assert r["next"] == {"call_seq": 4, "purpose": "kill_mutant", "target": "solution.x_f__mutmut_4"}


def test_kill_attempts_kept_none_without_suite_and_last_target_has_no_next(tmp_path):
    m2, calls, _, _ = _kill_fixture(tmp_path)
    [r] = pa.kill_attempts(m2, calls[:-1], None)
    assert r["kept_attempt"] is None and r["next"] is None


def test_validity_by_purpose_counts_first_final_and_kills():
    recs = [_record(1, "initial", 1, "accepted"), _record(2, "more", 2, "rejected", attempts=[
                {"attempt": 0, "test_name": "t", "status": "original_failed", "reason": ""}]),
            {**_record(3, "kill", 3, "accepted", target="m"), "first_attempt_kills_target": True},
            {**_record(4, "kill", 4, "accepted_missed_target", target="m2", attempts=[
                {"attempt": 0, "test_name": "t4", "status": "missed_target", "reason": ""}]),
             "first_attempt_kills_target": False}]
    rows = pa.validity_by_purpose({"T": {"M2": {"test_records": recs}}})
    by = {r["origin"]: r for r in rows}
    assert all(r["method"] == "M2" for r in rows)
    assert (by["more"]["tests"], by["more"]["first_valid"], by["more"]["final_valid"]) == (1, 0, 0)
    assert (by["kill"]["first_valid"], by["kill"]["final_valid"]) == (2, 2)
    assert (by["kill"]["first_kills"], by["kill"]["final_kills"]) == (1, 1) and "first_kills" not in by["initial"]
    assert pa._pct(1, 4) == "1/4 (25%)" and pa._pct(0, 0) == "—"


def test_build_with_comparison_and_manual_section_is_kept(tmp_path, monkeypatch):
    base, out, ws_root, _ = _toy_pilot(tmp_path)
    text = pa.build(base, out, ws_root, compare=out)
    assert "## 7. Every M2 kill attempt" in text and "## 8. Comparison with `results/pilot`" in text
    assert "(1 invocation(s))." in text
    monkeypatch.setattr(pa, "load_config", lambda p: type("C", (), {"paths": type("P", (), {"workspaces": "workspaces"})})())
    (out / "analysis.md").write_text("old generated part\n\n" + pa.MANUAL_MARKER + "\nmy notes\n")
    assert pa.main(["--config", str(base / "config.yaml"), "--out", str(out), "--compare-with", str(out)]) == 0
    new = (out / "analysis.md").read_text()
    assert "old generated part" not in new and new.rstrip().endswith(pa.MANUAL_MARKER + "\nmy notes")
