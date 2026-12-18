"""Analysis of a finished M5 pilot, built only from the files the pilot saved.

    python -m mgtg.analysis.pilot_analysis --out results/m5_pilot_small

No model calls and no test runs. Inputs:
  <out>/selection.json, <out>/manifest.json, <out>/cells/<ws>__<M0|M1|M2>.json (final per-mutant statuses,
  per-test records, M2 rounds), and for every M1/M2 cell its `log_dir`/llm_calls.jsonl (raw prompts,
  outputs, tokens, latency; under results/runs/, git-ignored).
Mutant diffs: the cells store only mutant ids and statuses. The diffs are rebuilt from the saved
`<workspaces>/humaneval/<ws>/solution.py` with mutmut's own mutant generator and diff function (mutants
are generated, no test is run, no outcome is recomputed). They are cross-checked against the diffs that
were sent in the M2 kill-mutant prompts.
Output: <out>/analysis.md. Text below MANUAL_MARKER in an existing analysis.md is kept.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from mgtg.config import load_config

KILLED_STATUSES = ("killed", "timeout", "segfault", "suspicious")   # D7: these count as killed
METHODS = ("M0", "M1", "M2")
MANUAL_MARKER = "<!-- manual review below: kept when this file is regenerated -->"


# ----------------------------------------------------------------------------------------- loading

def load_cells(out: Path) -> dict[str, dict[str, dict]]:
    cells: dict[str, dict[str, dict]] = defaultdict(dict)
    for p in sorted((out / "cells").glob("*.json")):
        ws, method = p.stem.split("__")
        cells[ws][method] = json.loads(p.read_text(encoding="utf-8"))
    return dict(cells)


def load_calls(base: Path, cell: dict) -> list[dict]:
    path = base / cell["log_dir"] / "llm_calls.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def is_killed(status: str) -> bool:
    return status in KILLED_STATUSES


def ms_text(killed: int, total: int) -> str:
    return f"{killed}/{total} = {killed / total:.3f}" if total else "n/a"


def short_id(name: str) -> str:
    """'solution.x_find_zero__mutmut_15' -> 'find_zero#15'."""
    m = re.fullmatch(r"(?:.*\.)?x_(.+)__mutmut_(\d+)", name)
    return f"{m.group(1)}#{m.group(2)}" if m else name


def _mutant_sort_key(name: str) -> tuple[str, int]:
    m = re.fullmatch(r"(.*)__mutmut_(\d+)", name)
    return (m.group(1), int(m.group(2))) if m else (name, 0)


# ------------------------------------------------------------------------------------------- diffs

_DIFF_SCRIPT = r"""
import json, sys
from pathlib import Path
import mutmut.__main__ as mm
res = mm.create_file_mutants(Path("solution.py"))
if res.error:
    raise res.error
src = Path("mutants/solution.py").read_text(encoding="utf-8")
names = json.loads(sys.stdin.read())
if names is None:
    names = list(json.loads(Path("mutants/solution.py.meta").read_text(encoding="utf-8"))["exit_code_by_key"])
print(json.dumps({n: mm.get_diff_for_mutant(n, source=src, path="solution.py") for n in names}))
"""


def regenerate_diffs(solution: Path, names: list[str] | None = None, python: str = sys.executable) -> dict[str, str]:
    """Diffs of the given mutants (all if `names` is None) of `solution`, from mutmut's generator (no tests run)."""
    with tempfile.TemporaryDirectory(prefix="mgtg_diffs_") as tmp:
        t = Path(tmp)
        (t / "solution.py").write_bytes(solution.read_bytes())
        (t / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["solution.py"]\n', encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("MUTANT")}
        res = subprocess.run([python, "-I", "-c", _DIFF_SCRIPT], cwd=t, input=json.dumps(names),
                             capture_output=True, text=True, env=env, timeout=300)
        if res.returncode != 0:
            raise RuntimeError(f"diff regeneration failed for {solution}: {res.stderr[-2000:]}")
        return json.loads(res.stdout.strip().splitlines()[-1])   # mutmut prints the file name first


def prompt_diffs(calls: Iterable[dict]) -> dict[str, str]:
    """target mutant -> the diff shown in its kill-mutant prompt (first attempt of the call)."""
    found: dict[str, str] = {}
    for c in calls:
        target = (c.get("context") or {}).get("target_mutant")
        if c.get("purpose") != "kill_mutant" or c.get("kind") != "initial" or not target:
            continue
        text = "\n".join(m["content"] for m in c["messages"] if m["role"] == "user")
        m = re.search(r"<mutant_diff>\n(.*?)</mutant_diff>", text, re.S)
        if m:
            found[target] = m.group(1)
    return found


def changed_lines(diff: str) -> tuple[list[str], list[str]]:
    old = [l[1:] for l in diff.splitlines() if l.startswith("-") and not l.startswith("---")]
    new = [l[1:] for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")]
    return old, new


def short_change(diff: str) -> tuple[str, str]:
    """(original line(s), 'a → b') where a/b are the differing fragments, widened to whitespace."""
    old_l, new_l = changed_lines(diff)
    old, new = " ⏎ ".join(s.strip() for s in old_l), " ⏎ ".join(s.strip() for s in new_l)
    if not old_l and not new_l:
        return "", "(no diff)"
    p = 0
    while p < min(len(old), len(new)) and old[p] == new[p]:
        p += 1
    s = 0
    while s < min(len(old), len(new)) - p and old[len(old) - 1 - s] == new[len(new) - 1 - s]:
        s += 1
    while p > 0 and not old[p - 1].isspace():
        p -= 1
    a_end, b_end = len(old) - s, len(new) - s
    while a_end < len(old) and not old[a_end].isspace():
        a_end += 1
        b_end += 1
    return old, f"{old[p:a_end] or '∅'} → {new[p:b_end] or '∅'}"


# --------------------------------------------------------------------------------- 1. per mutant

def per_mutant_rows(cells: dict[str, dict], diffs: dict[str, str]) -> list[dict[str, Any]]:
    m0 = cells["M0"]["final"]["mutant_status"]
    targeted = set(cells.get("M2", {}).get("targeted", {}))
    rows = []
    for name in sorted(m0, key=_mutant_sort_key):
        st = {m: cells[m]["final"]["mutant_status"].get(name) for m in METHODS if m in cells}
        line, change = short_change(diffs.get(name, ""))
        rows.append({"mutant": name, "line": line, "change": change, "status": st,
                     "survives_all": all(s is not None and not is_killed(s) for s in st.values()),
                     "m2_targeted": name in targeted})
    return rows


def _st(s: str | None) -> str:
    if s is None:
        return "—"
    return "killed" if s == "killed" else ("**survived**" if s in ("survived", "no_tests") else f"killed ({s})")


# --------------------------------------------------------------------------------- 2. trajectory

def m2_trajectory(m2: dict) -> list[dict[str, Any]]:
    """One row per measurement: initial suite, then after every round that made picks."""
    rounds = m2.get("rounds", [])
    final = m2["final"]
    by_target: dict[str, dict] = {t["target_mutant"]: t for t in m2["test_records"] if t["target_mutant"]}
    rows: list[dict[str, Any]] = []
    for i, rnd in enumerate(rounds):
        n, surv = rnd.get("n_mutants"), rnd.get("n_survivors")
        stage = "initial suite" if i == 0 else f"after round {i}"
        rows.append({"stage": stage, "calls_used": rnd["calls_used_before"], "n_tests": rnd["n_tests"],
                     "killed": None if n is None else n - surv, "n_mutants": n, "source": f"round {i + 1} mutmut"})
    last_calls = m2["budget"]["calls_used"]
    rows.append({"stage": "final suite", "calls_used": last_calls, "n_tests": len(m2["suite_files"]),
                 "killed": final["n_killed"], "n_mutants": final["n_mutants"], "source": "final mutmut"})
    # round i's picks and their test outcomes belong to the row that measures the suite after round i
    for i, rnd in enumerate(rounds):
        picks = rnd.get("picks") or []
        outcomes = Counter()
        for p in picks:
            rec = by_target.get(p)
            outcomes[rec["status"] if rec else "not_called"] += 1
        for p in rnd.get("skipped_already_killed") or []:
            outcomes["skipped_already_killed"] += 1
        rows[i + 1]["picks"] = picks
        rows[i + 1]["outcomes"] = dict(outcomes)
        nxt = rounds[i + 1]["calls_used_before"] if i + 1 < len(rounds) else last_calls
        rows[i + 1]["round_calls"] = nxt - rnd["calls_used_before"]
    return rows


def initial_suite_identical(out: Path, ws: str, m1: dict, m2: dict) -> tuple[bool, str]:
    """True if M1's and M2's initial phases produced the same records and byte-identical kept files."""
    def initial(c: dict) -> list[tuple]:
        return [(t["seq"], t["final_name"], t["status"], tuple(a["status"] for a in t["attempts"]))
                for t in c["test_records"] if t["origin"] == "initial"]
    if initial(m1) != initial(m2):
        return False, "initial test records differ"
    for t in m1["test_records"]:
        if t["origin"] != "initial" or not t["final_name"]:
            continue
        f1 = out / "suites" / ws / m1["cell"] / f"{t['final_name']}.py"
        f2 = out / "suites" / ws / m2["cell"] / f"{t['final_name']}.py"
        if not (f1.exists() and f2.exists()) or f1.read_bytes() != f2.read_bytes():
            return False, f"kept file {t['final_name']}.py differs or is missing"
    n = sum(1 for t in m1["test_records"] if t["origin"] == "initial" and t["final_name"])
    return True, f"same {len(initial(m1))} initial test records, {n} kept files byte-identical"


def m1_kept_by_call(m1: dict) -> list[tuple[int, int]]:
    """(generation call_seq, cumulative kept tests) for M1."""
    kept = Counter(t["call_seq"] for t in m1["test_records"] if t["final_name"])
    gen_calls = sorted({t["call_seq"] for t in m1["test_records"]})
    total, rows = 0, []
    for c in gen_calls:
        total += kept.get(c, 0)
        rows.append((c, total))
    return rows


# --------------------------------------------------------------------------------- 3. consistency

def consistency_rows(m2: dict) -> list[dict[str, Any]]:
    final = m2["final"]["mutant_status"]
    rows = []
    for t in m2["test_records"]:
        if not t["target_mutant"]:
            continue
        fs = final.get(t["target_mutant"])
        expect_killed = t["status"] == "accepted"
        rows.append({"seq": t["seq"], "target": t["target_mutant"], "status": t["status"],
                     "final_status": fs, "mismatch": expect_killed and not (fs and is_killed(fs))})
    return rows


# --------------------------------------------------------------------------------- 4. rejections

def reason_category(status: str, reason: str) -> str:
    if status == "accepted":
        return "valid (accepted)"
    if status == "missed_target":
        return "valid, missed target"
    if status == "rejected_static":
        m = re.search(r"\[(\w+)\]", reason)
        tag = m.group(1) if m else "other"
        if tag == "syntax" and "line continuation" in reason:
            return "static: syntax (literal \\n in code)"
        if tag == "top_level":
            return "static: assert at module level"
        return f"static: {tag}"
    if status == "original_failed":
        if re.search(r"NameError: name '\w+' is not defined", reason):
            return "fails on original: NameError (missing import)"
        if "AssertionError" in reason or re.search(r": assert ", reason):
            return "fails on original: wrong expected value"
        m = re.search(r"(\w+(?:Error|Exception))", reason)
        return f"fails on original: {m.group(1) if m else 'other'}"
    if status == "original_timeout":
        return "timeout on original"
    if status == "truncated":
        return "truncated at output cap (no format repair, D24)"
    if status == "no_parse":
        return "no parse (output cut at token cap)" if "token limit" in reason else "no parse"
    return status


def rejection_tables(cell: dict) -> dict[str, Any]:
    first, repair, final = Counter(), Counter(), Counter()
    transitions = Counter()
    for t in cell["test_records"]:
        a0 = t["attempts"][0]
        c0 = reason_category(a0["status"], a0["reason"])
        first[c0] += 1
        last = t["attempts"][-1]
        cl = reason_category(last["status"], last["reason"])
        final[cl] += 1
        if len(t["attempts"]) > 1:
            repair[cl] += 1
            transitions[(c0, cl)] += 1
    return {"first": first, "repair": repair, "final": final, "transitions": transitions}


def merge_counters(items: Iterable[dict[str, Counter]]) -> dict[str, Counter]:
    out: dict[str, Counter] = defaultdict(Counter)
    for d in items:
        for k, v in d.items():
            out[k].update(v)
    return out


# ------------------------------------------------------------------------------- 5. length calls

def decode_json_string_prefix(raw: str, key: str) -> tuple[str | None, bool]:
    """Decode the (possibly truncated) JSON string value of `key`. Returns (text, complete)."""
    m = re.search(r'"' + re.escape(key) + r'"\s*:\s*"', raw)
    if not m:
        return None, False
    out, i = [], m.end()
    esc = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f"}
    while i < len(raw):
        ch = raw[i]
        if ch == '"':
            return "".join(out), True
        if ch == "\\":
            if i + 1 >= len(raw):
                break
            nx = raw[i + 1]
            if nx == "u":
                if i + 6 > len(raw):
                    break
                out.append(chr(int(raw[i + 2:i + 6], 16)))
                i += 6
                continue
            out.append(esc.get(nx, nx))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out), False


def degeneration_stats(code: str, window: int = 40) -> dict[str, Any]:
    lines = [l for l in code.splitlines() if l.strip()]
    tail = lines[-window:]
    asserts = [l for l in tail if l.strip().startswith("assert")]
    comments = [l for l in tail if l.strip().startswith("#")]
    lens = [len(l) for l in asserts[:-1]]   # the very last line may be cut mid-way
    growing_pairs = sum(1 for a, b in zip(lens, lens[1:]) if b > a)
    n_pairs = max(len(lens) - 1, 0)
    st = {"lines_total": len(lines), "asserts_total": sum(1 for l in lines if l.strip().startswith("assert")),
          "tail_lines": len(tail), "tail_assert_share": len(asserts) / len(tail) if tail else 0.0,
          "tail_comment_share": len(comments) / len(tail) if tail else 0.0,
          "tail_distinct_lines": len(set(tail)),
          "growing_pair_share": growing_pairs / n_pairs if n_pairs else 0.0}
    if st["tail_assert_share"] >= 0.8 and st["growing_pair_share"] >= 0.8:
        label = "growing asserts (each assert longer than the previous)"
    elif st["tail_assert_share"] >= 0.8 and st["tail_distinct_lines"] <= max(10, len(tail) // 4):
        label = "repeating asserts (a short cycle of identical asserts)"
    elif st["tail_comment_share"] >= 0.8:
        label = "repeating comment lines"
    else:
        label = "other"
    st["label"] = label
    return st


def clip(line: str, width: int = 160) -> str:
    return line if len(line) <= width else f"{line[:width]} …[+{len(line) - width} chars]"


# ------------------------------------------------------------------------- truncation / placeholders

TRUNCATED_STOPS = ("length", "max_tokens")
# D23 example placeholders that must never survive into a generated test
PLACEHOLDER_RE = re.compile(r"<(?:input|expected|behaviour)>|<one sentence|<an input|\$entry_point")


def generated_tests(call: dict) -> list[dict]:
    """Tests in one parsed answer: a suite (`tests`), a kill answer (`test`) or a repair answer (one test)."""
    parsed = call.get("parsed")
    if not isinstance(parsed, dict):
        return []
    if isinstance(parsed.get("tests"), list):
        return parsed["tests"]
    if isinstance(parsed.get("test"), dict):
        return [parsed["test"]]
    return [parsed] if "test_code" in parsed else []


def has_placeholder(test: dict) -> bool:
    return any(PLACEHOLDER_RE.search(str(test.get(k, ""))) for k in ("test_name", "test_code", "target_behavior"))


def purpose_rows(calls_by_method: dict[str, list[dict]]) -> list[dict[str, Any]]:
    rows = []
    for m, cs in calls_by_method.items():
        for g in sorted({call_group(c) for c in cs}):
            sub = [c for c in cs if call_group(c) == g]
            tests = [t for c in sub for t in generated_tests(c)]
            caps = sorted({c.get("num_predict") or c.get("max_tokens") for c in sub} - {None})
            rows.append({"method": m, "purpose": g, "calls": len(sub),
                         "truncated": sum(1 for c in sub if c.get("stop_reason") in TRUNCATED_STOPS),
                         "caps": caps, "tests": len(tests), "placeholder_tests": sum(map(has_placeholder, tests))})
    return rows


# ---------------------------------------------------------------------------------------- latency

def call_group(c: dict) -> str:
    return "format_repair" if c.get("kind") == "format_repair" else c["purpose"]


def latency_summary(calls: list[dict]) -> dict[str, Any]:
    lat = [c["latency_s"] for c in calls if c.get("latency_s") is not None]
    if not lat:
        return {"n": 0}
    eval_s = sum(c["provider_meta"]["eval_duration"] / 1e9 for c in calls
                 if (c.get("provider_meta") or {}).get("eval_duration"))
    out_tok = sum(c["output_tokens"] or 0 for c in calls if (c.get("provider_meta") or {}).get("eval_duration"))
    return {"n": len(lat), "sum": sum(lat), "mean": statistics.mean(lat), "median": statistics.median(lat),
            "min": min(lat), "max": max(lat), "out_tokens_mean": statistics.mean(c["output_tokens"] or 0 for c in calls),
            "tok_per_s": out_tok / eval_s if eval_s else None}



# ------------------------------------------------------------------------------ 7. kill attempts

def _feedback_text(call: dict) -> str:
    """The rejection reason a repair request fed back (the text between <error> tags of its last user turn)."""
    user = [m["content"] for m in call.get("messages", []) if m["role"] == "user"]
    m = re.search(r"<error>\n?(.*?)\n?</error>", user[-1] if user else "", re.S)
    return m.group(1).strip() if m else ""


def _answer_test(call: dict) -> dict:
    parsed = call.get("parsed")
    if not isinstance(parsed, dict):
        return {}
    return parsed["test"] if isinstance(parsed.get("test"), dict) else parsed


def _kept_attempt(rec: dict, codes: list[str | None], suite_file: Path | None) -> int | None:
    """Index of the attempt whose code is the kept file (exact text, or text with the logged rename applied)."""
    if suite_file is None or not suite_file.exists():
        return None
    text = suite_file.read_text(encoding="utf-8")
    for i, (att, code) in enumerate(zip(rec["attempts"], codes)):
        if code is None:
            continue
        variants = [code]
        if att.get("renamed_from"):
            variants.append(code.replace(att["renamed_from"], att["test_name"]))
        if any(v.strip() == text.strip() for v in variants):
            return i
    return None


def kill_attempts(m2: dict, calls: list[dict], suite_dir: Path | None = None) -> list[dict[str, Any]]:
    """Every M2 kill attempt: target, the prompt diff, the model's analysis, each attempt's code, validation
    status and reason, the feedback each repair request carried, which version was kept, and the next call."""
    final = m2["final"]["mutant_status"]
    # the prompt is in the first request of a call; its answer in the last one (a format repair, if any)
    kill_first = {(c.get("context") or {}).get("call_seq"): c for c in reversed(calls)
                  if c.get("purpose") == "kill_mutant"}
    kill_last = {(c.get("context") or {}).get("call_seq"): c for c in calls if c.get("purpose") == "kill_mutant"}
    repairs = {((c.get("context") or {}).get("test_seq"), (c.get("context") or {}).get("repair")): c
               for c in calls if str(c.get("purpose", "")).startswith("repair")}
    seq_order = sorted({(c.get("context") or {}).get("call_seq") for c in calls
                        if c.get("kind") == "initial" and (c.get("context") or {}).get("call_seq") is not None})
    by_seq = {(c.get("context") or {}).get("call_seq"): c for c in calls if c.get("kind") == "initial"}
    rounds = {p: r["round"] for r in m2.get("rounds", []) for p in r.get("picks") or []}
    rows = []
    for rec in m2["test_records"]:
        if not rec.get("target_mutant"):
            continue
        kc = kill_last.get(rec["call_seq"])
        prompt = "\n".join(m["content"] for m in (kill_first.get(rec["call_seq"]) or {}).get("messages", [])
                           if m["role"] == "user")
        dm = re.search(r"<mutant_diff>\n(.*?)</mutant_diff>", prompt, re.S)
        steps, codes, last_seq = [], [], rec["call_seq"]
        for i, att in enumerate(rec["attempts"]):
            call = kc if i == 0 else repairs.get((rec["seq"], i))
            if call is not None:
                last_seq = (call.get("context") or {}).get("call_seq", last_seq)
            t = _answer_test(call or {})
            codes.append(t.get("test_code"))
            steps.append({"attempt": i, "call_seq": ((call or {}).get("context") or {}).get("call_seq"),
                          "purpose": (call or {}).get("purpose"), "feedback": _feedback_text(call) if i and call else None,
                          "test_name": att["test_name"], "test_code": t.get("test_code"),
                          "target_behavior": t.get("target_behavior"), "status": att["status"],
                          "reason": att.get("reason", ""), "stop_reason": (call or {}).get("stop_reason"),
                          "output_tokens": (call or {}).get("output_tokens")})
        sf = (suite_dir / Path(rec["file"]).name) if (suite_dir is not None and rec.get("file")) else None
        later = [s for s in seq_order if s > last_seq]
        nxt = by_seq[later[0]] if later else None
        rows.append({"seq": rec["seq"], "target": rec["target_mutant"], "round": rounds.get(rec["target_mutant"]),
                     "diff": dm.group(1) if dm else None,
                     "analysis": ((kc or {}).get("parsed") or {}).get("analysis") if kc else None,
                     "steps": steps, "status": rec["status"], "final_name": rec.get("final_name"),
                     "kept_attempt": _kept_attempt(rec, codes, sf),
                     "target_final": final.get(rec["target_mutant"]),
                     "next": None if nxt is None else {
                         "call_seq": (nxt.get("context") or {}).get("call_seq"), "purpose": nxt.get("purpose"),
                         "target": (nxt.get("context") or {}).get("target_mutant")}})
    return rows


# ------------------------------------------------------------------------- 8. pilot comparison

def validity_by_purpose(cells: dict[str, dict[str, dict]]) -> list[dict[str, Any]]:
    """Per method and generating purpose (origin of the test): first-attempt and final validity (passes on
    the original), and for kill tests also whether the target was killed."""
    rows = []
    for m in ("M1", "M2"):
        tests = [t for d in cells.values() if m in d for t in d[m]["test_records"]]
        for origin in sorted({t["origin"] for t in tests}):
            ts = [t for t in tests if t["origin"] == origin]
            row = {"method": m, "origin": origin, "tests": len(ts),
                   "first_valid": sum(bool(t["first_attempt_valid"]) for t in ts),
                   "final_valid": sum(bool(t["final_valid"]) for t in ts),
                   "repaired": sum(1 for t in ts if t["n_repairs"] > 0)}
            if origin == "kill":
                row["first_kills"] = sum(bool(t.get("first_attempt_kills_target")) for t in ts)
                row["final_kills"] = sum(t["status"] == "accepted" for t in ts)
            rows.append(row)
    return rows


def _pct(a: int, n: int) -> str:
    return f"{a}/{n} ({a / n:.0%})" if n else "—"


# ----------------------------------------------------------------------------------------- render

def _fmt(x: Any, nd: int = 1) -> str:
    if x is None:
        return "—"
    return f"{x:.{nd}f}" if isinstance(x, float) else str(x)


def _table(head: list[str], rows: list[list[Any]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in r) + " |" for r in rows]
    return out


def build(base: Path, out: Path, workspaces: Path, compare: Path | None = None) -> str:
    selection = json.loads((out / "selection.json").read_text(encoding="utf-8"))
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    cells = load_cells(out)
    order = [w for w in selection["chosen"] if w in cells]
    calls = {(ws, m): load_calls(base, c) for ws, d in cells.items() for m, c in d.items() if m != "M0"}

    L: list[str] = []
    L += [f"# M5 pilot ({out.name}) — analysis from saved files",
          "",
          f"Generated by `python -m mgtg.analysis.pilot_analysis --out {out.relative_to(base)}`. "
          "No model calls and no test runs: every number below is read from the files listed here.",
          "",
          "Inputs:",
          f"- `{out.relative_to(base)}/cells/*.json` (final per-mutant mutmut statuses, per-test records, M2 rounds),",
          f"  `selection.json`, `manifest.json` ({len(manifest['runs'])} invocation(s)"
          + ("; the pilot was resumed after interruptions, finished cells were kept)." if len(manifest["runs"]) > 1
             else ")."),
          "- per-call logs (`llm_calls.jsonl`, git-ignored) of the run that produced each M1/M2 cell:"]
    for (ws, m), cs in sorted(calls.items()):
        L.append(f"  - {ws} {m}: `{cells[ws][m]['log_dir']}` ({len(cs)} records; cell reports "
                 f"{cells[ws][m]['llm']['calls']} calls)")
    L += ["- mutant diffs: rebuilt from the saved `solution.py` of each workspace with mutmut's own mutant "
          "generator and diff function (generation only, no test run, no outcome recomputed); checked against "
          "the diffs saved in the M2 kill-mutant prompts (result below).",
          "",
          "Conventions: statuses are mutmut's (`timeout` counts as killed, D7). MS = killed / all mutants (no "
          "equivalence filter; E is computed only at analysis time over all final runs, D8). "
          "Mutant ids are shortened: `find_zero#15` = `solution.x_find_zero__mutmut_15`.",
          ""]

    # diffs
    all_diffs: dict[str, dict[str, str]] = {}
    checks = []
    for ws in order:
        names = sorted(cells[ws]["M0"]["final"]["mutant_status"], key=_mutant_sort_key)
        all_diffs[ws] = regenerate_diffs(workspaces / ws / "solution.py", names)
        for m in ("M1", "M2"):
            if m in cells[ws]:
                other = set(cells[ws][m]["final"]["mutant_status"])
                checks.append((ws, f"mutant ids {m} = M0", other == set(names)))
        pd = prompt_diffs(calls.get((ws, "M2"), []))
        for tgt, d in pd.items():
            checks.append((ws, f"diff of {short_id(tgt)} = prompt diff", all_diffs[ws].get(tgt, "").strip() == d.strip()))
    n_ok = sum(ok for *_, ok in checks)
    n_prompt = sum(1 for _, what, _ in checks if "prompt" in what)
    L += [f"Diff check: {n_ok} of {len(checks)} checks passed ({n_prompt} regenerated diffs compared with the "
          "diff text in the kill-mutant prompts; mutant id sets of M1 and M2 compared with M0)."]
    bad = [f"{ws}: {what}" for ws, what, ok in checks if not ok]
    if bad:
        L += ["**Failed checks:** " + "; ".join(bad)]
    L.append("")

    # overview
    L += ["## Overview", ""]
    rows = []
    for ws in order:
        d = cells[ws]
        r = [d["M0"]["cut_id"]]
        for m in METHODS:
            f = d[m]["final"]
            r.append(ms_text(f["n_killed"], f["n_mutants"]))
        r += [d["M1"]["llm"]["calls"], d["M2"]["llm"]["calls"], d["M2"]["stop_reason"]]
        rows.append(r)
    L += _table(["Task", "MS M0", "MS M1", "MS M2", "M1 calls", "M2 calls", "M2 stop"], rows) + [""]

    # 1. per mutant
    L += ["## 1. Per-mutant outcomes (M0, M1, M2 final suites)", "",
          "⚠ = survives all three final suites: candidate for \"possibly equivalent\" (only a candidate: D8 "
          "decides over all final runs, all seeds and models). 🎯 = targeted by M2.", ""]
    cand_total = 0
    for ws in order:
        prow = per_mutant_rows(cells[ws], all_diffs[ws])
        cands = [r for r in prow if r["survives_all"]]
        cand_total += len(cands)
        L += [f"### {cells[ws]['M0']['cut_id']} ({len(prow)} mutants; survive all three: {len(cands)})", ""]
        L += _table(["Mutant", "Original line", "Change", "M0", "M1", "M2", ""],
                    [[short_id(r["mutant"]), f"`{r['line']}`", f"`{r['change']}`",
                      *(_st(r["status"].get(m)) for m in METHODS),
                      ("⚠" if r["survives_all"] else "") + (" 🎯" if r["m2_targeted"] else "")] for r in prow])
        L.append("")
    L += [f"Total candidates (survive M0, M1 and M2) over the {len(order)} tasks: {cand_total}.", ""]

    # 2. trajectories
    L += ["## 2. Trajectories", "",
          "### M2 (measured: mutmut at the start of every round, and the final evaluation)", "",
          "Each row is a mutmut measurement of the suite at that point. \"targets / outcomes\" are the survivors "
          "picked in the round that ends at that row and what happened to the one test generated for each "
          "(accepted = kills its target; accepted_missed_target = kept, D3; rejected).", ""]
    for ws in order:
        m2 = cells[ws]["M2"]
        traj = m2_trajectory(m2)
        L += [f"**{m2['cut_id']}** (stop: {m2['stop_reason']}; B = {m2['budget']['B']})", ""]
        trow = []
        for r in traj:
            oc = ", ".join(f"{k} {v}" for k, v in sorted(r.get("outcomes", {}).items()))
            picks = ", ".join(short_id(p) for p in r.get("picks", []))
            trow.append([r["stage"], r["calls_used"], r.get("round_calls", "—"), r["n_tests"],
                         ms_text(r["killed"], r["n_mutants"]) if r["n_mutants"] else "—",
                         picks or "—", oc or "—", r["source"]])
        L += _table(["Stage", "Calls used so far", "Calls in round", "Tests in suite", "MS", "Targets picked",
                     "Outcomes", "Measured by"], trow) + [""]

    L += ["### M1", "",
          "M1 has no intermediate mutmut run: only the final suite is evaluated (by design, so no mutant "
          "information reaches the baseline). The MS after M1's initial call is therefore **not measured in the "
          "M1 cell**. It is available indirectly where M1's initial phase and M2's initial phase are identical "
          "(same prompt and per-call seeds, D22; M2's calls are cache replays of M1's): then M2's round-1 "
          "mutmut run measured exactly the suite M1 had after its initial phase. Checked per task below "
          "(records + byte comparison of the kept files); nothing is recomputed.", ""]
    mrows = []
    for ws in order:
        m1, m2 = cells[ws]["M1"], cells[ws]["M2"]
        same, detail = initial_suite_identical(out, ws, m1, m2)
        r1 = (m2.get("rounds") or [{}])[0]
        after_init = ms_text(r1["n_mutants"] - r1["n_survivors"], r1["n_mutants"]) if same and r1.get("n_mutants") else "not available"
        init_calls = r1.get("calls_used_before", "—") if same else "—"
        mrows.append([m1["cut_id"], "yes" if same else "no", detail, init_calls, after_init,
                      ms_text(m1["final"]["n_killed"], m1["final"]["n_mutants"]), m1["budget"]["calls_used"]])
    L += _table(["Task", "Initial phase identical to M2's", "Check", "Calls in initial phase",
                 "MS after initial phase (M2 round-1 measurement)", "MS final", "Calls final"], mrows) + [""]
    L += ["Kept M1 tests after each generation call (cumulative; repairs are attributed to the call whose "
          "test they repair):", ""]
    for ws in order:
        seq = ", ".join(f"call {c}: {k}" for c, k in m1_kept_by_call(cells[ws]["M1"]))
        L.append(f"- {cells[ws]['M1']['cut_id']}: {seq}")
    L.append("")

    # 3. consistency
    L += ["## 3. Consistency: M2 \"accepted\" tests vs. M2's final mutmut evaluation", "",
          "A kill test is `accepted` only if, at validation time, it passed on the original and failed on its "
          "target. Its target must then be killed in the final evaluation of the same suite. "
          "`accepted_missed_target` and rejected tests are listed for completeness (no expectation).", ""]
    crow, mism = [], []
    for ws in order:
        for r in consistency_rows(cells[ws]["M2"]):
            crow.append([cells[ws]["M2"]["cut_id"], r["seq"], short_id(r["target"]), r["status"],
                         r["final_status"], "**MISMATCH**" if r["mismatch"] else ("ok" if r["status"] == "accepted" else "—")])
            if r["mismatch"]:
                mism.append((ws, r))
    L += _table(["Task", "Test seq", "Target", "Validation status", "Target in final M2 run", "Check"], crow) + [""]
    n_acc = sum(1 for r in crow if r[3] == "accepted")
    L += [f"Accepted kill tests: {n_acc}. Mismatches: {len(mism)}."
          + (" Nothing to explain." if not mism else " See the cause analysis below."), ""]
    for ws, r in mism:
        L += [f"- {ws} {short_id(r['target'])}: accepted at validation but `{r['final_status']}` in the final run. "
              "Cause: TBD (needs inspection)."]

    # 4. rejections
    L += ["## 4. Validation outcomes and rejection reasons (RQ2 view)", "",
          "Per generated test (a record also exists for a call whose answer could not be parsed). "
          "\"First attempt\" = outcome of the test as generated; \"after repair\" = outcome of the single repair "
          "attempt (r = 1), only for tests that got one; \"final\" = what the test ended as. Categories come "
          "from the validator's status and message.", ""]
    for m in ("M1", "M2"):
        per = merge_counters(rejection_tables(cells[ws][m]) for ws in order)
        tests = [t for ws in order for t in cells[ws][m]["test_records"]]
        n = len(tests)
        fv = sum(t["first_attempt_valid"] for t in tests)
        fin = sum(t["final_valid"] for t in tests)
        rep = [t for t in tests if t["n_repairs"] > 0]
        rep_ok = sum(1 for t in rep if t["final_valid"])
        unrepaired_invalid = sum(1 for t in tests if not t["first_attempt_valid"] and t["n_repairs"] == 0)
        L += [f"### {m} (all {len(order)} tasks)", "",
              f"- tests generated: {n}; valid on first attempt: {fv} ({fv / n:.0%}); valid after repair: {fin} "
              f"({fin / n:.0%}).",
              f"- tests that got a repair call: {len(rep)}; repaired to valid: {rep_ok}. Invalid first attempts "
              f"without a repair (budget exhausted, or the answer could not be parsed): {unrepaired_invalid}.", ""]
        cats = sorted(set(per["first"]) | set(per["final"]) | set(per["repair"]),
                      key=lambda c: (not c.startswith("valid"), c))
        L += _table(["Category", "First attempt", "Repair attempt", "Final"],
                    [[c, per["first"].get(c, 0), per["repair"].get(c, 0), per["final"].get(c, 0)] for c in cats])
        by_origin: dict[str, Counter] = defaultdict(Counter)
        for t in tests:
            a0 = t["attempts"][0]
            by_origin[t["origin"]][reason_category(a0["status"], a0["reason"])] += 1
        origins = sorted(by_origin)
        L += ["", "First-attempt category by the call that generated the test (initial = first suite call, "
              "more = M1 follow-up calls, kill = M2 kill-mutant calls):", ""]
        L += _table(["Category", *origins], [[c, *(by_origin[o].get(c, 0) for o in origins)] for c in cats])
        L += ["", "Per task (first attempt → final, counts of tests):", ""]
        for ws in order:
            t = rejection_tables(cells[ws][m])
            f1 = ", ".join(f"{k} {v}" for k, v in sorted(t["first"].items()))
            f2 = ", ".join(f"{k} {v}" for k, v in sorted(t["final"].items()))
            L.append(f"- {cells[ws][m]['cut_id']}: first [{f1}] → final [{f2}]")
        L += ["", "Repair transitions (first-attempt category → repair-attempt category):", ""]
        L += _table(["First attempt", "After repair", "Tests"],
                    [[a, b, v] for (a, b), v in sorted(per["transitions"].items(), key=lambda x: -x[1])]) + [""]

    # 5. length calls
    L += ["## 5. Calls that hit the output cap (stop reason `length` / `max_tokens`)", ""]
    hits = [(ws, m, c) for (ws, m), cs in sorted(calls.items()) for c in cs if c.get("stop_reason") in TRUNCATED_STOPS]
    L += [f"Calls with stop reason `length` (Ollama) or `max_tokens` (Anthropic) in the logs of the final cells: **{len(hits)}** "
          f"requests from {len({(ws, m, c['context'].get('call_seq')) for ws, m, c in hits})} call sequence numbers: "
          f"{sum(1 for *_, c in hits if c.get('kind') == 'format_repair')} of them are format-repair requests. "
          "Every request counts toward B, so these took "
          f"{len(hits)} budget units and {sum(c['latency_s'] or 0 for *_, c in hits):.0f} s of model time. Summary:", ""]
    hrows = []
    for ws, m, c in hits:
        code, complete = decode_json_string_prefix(c["raw_output"] or "", "test_code")
        st = degeneration_stats(code or "")
        hrows.append([cells[ws][m]["cut_id"], m, c["context"].get("call_seq"), c["kind"], c["purpose"],
                      short_id(c["context"].get("target_mutant") or "—"), c["seed"], c["output_tokens"],
                      _fmt(c["latency_s"]), "yes" if c["cached"] else "no", st["asserts_total"], st["label"]])
    L += _table(["Task", "Method", "Call seq", "Kind", "Purpose", "Target", "Seed", "Output tokens",
                 "Latency s", "Cached", "Asserts in test_code", "Pattern (last 40 lines)"], hrows) + [""]
    L += ["The raw outputs are JSON whose `test_code` is one long string, so the raw text has only a few "
          "physical lines. Shown below: the last 40 lines of the decoded `test_code` (the string is cut at the "
          "cap; lines longer than 160 characters are clipped for display).", ""]
    for ws, m, c in hits:
        code, complete = decode_json_string_prefix(c["raw_output"] or "", "test_code")
        st = degeneration_stats(code or "")
        L += [f"### {cells[ws][m]['cut_id']} {m}, call {c['context'].get('call_seq')} ({c['kind']}), target "
              f"{short_id(c['context'].get('target_mutant') or '—')}",
              "",
              f"Output tokens {c['output_tokens']}, latency {_fmt(c['latency_s'])} s, raw length "
              f"{len(c['raw_output'] or '')} chars; decoded test_code: {st['lines_total']} non-empty lines, "
              f"{st['asserts_total']} asserts, string complete: {complete}. Last-40-line stats: assert share "
              f"{st['tail_assert_share']:.2f}, comment share {st['tail_comment_share']:.2f}, distinct lines "
              f"{st['tail_distinct_lines']}, share of consecutive asserts that grow {st['growing_pair_share']:.2f}. "
              f"→ **{st['label']}**.",
              "", "```text"]
        tail = [l for l in (code or (c["raw_output"] or "")).splitlines() if l.strip()][-40:]
        L += [clip(l) for l in tail] + ["```", ""]
    labels = Counter(degeneration_stats(decode_json_string_prefix(c["raw_output"] or "", "test_code")[0] or "")["label"]
                     for _, _, c in hits)
    L += ["Patterns over all cap hits: " + ", ".join(f"{k}: {v}" for k, v in labels.most_common()) + ".",
          "",
          "Growing-asserts degeneration (the pattern the v2 prompt rule \"at most 5 asserts, no series of growing "
          f"inputs\" targets): {labels.get('growing asserts (each assert longer than the previous)', 0)} of "
          f"{len(hits)} cap hits. The other hits are classified above; every hit counted as one budget unit and "
          "produced no usable test.", ""]

    # truncation and placeholders per purpose
    by_method = {m: [c for ws in order for c in calls.get((ws, m), [])] for m in ("M1", "M2")}
    prow = purpose_rows(by_method)
    L += ["## 5b. Truncated calls and unfilled template placeholders, per purpose", "",
          "From every call record in the final cells' logs (cache replays included, as each cell counts them). "
          "Truncated = stop reason `length` / `max_tokens`. Cap = the output cap logged with the calls "
          "(`num_predict` / `max_tokens`). Placeholder = a generated test (name, code or target_behavior) that still "
          "contains a placeholder of the D23 example (`<input>`, `<expected>`, `<behaviour>` e.g. `test_<behaviour>`, "
          "`<one sentence…`, `<an input…`, `$entry_point`). Tests are counted from the parsed answers, before validation.", ""]
    L += _table(["Method", "Purpose", "Calls", "Truncated", "Cap", "Tests in parsed answers", "Tests with placeholder"],
                [[r["method"], r["purpose"], r["calls"], r["truncated"], ", ".join(map(str, r["caps"])) or "—",
                  r["tests"], r["placeholder_tests"]] for r in prow])
    L += ["", f"Totals: truncated calls {sum(r['truncated'] for r in prow)}; generated tests with an unfilled "
          f"placeholder {sum(r['placeholder_tests'] for r in prow)} of {sum(r['tests'] for r in prow)}.", ""]

    # latency
    L += ["## Per-call latency, M1 vs M2", "",
          "From the `latency_s` of every call record in the final cells' logs. Cache hits carry the latency "
          "logged when the call was made live (e.g. M2's replays of M1's initial calls). "
          "Output tokens/s = output tokens / Ollama `eval_duration`.", ""]
    lrows = []
    for m in ("M1", "M2"):
        cs = [c for ws in order for c in calls.get((ws, m), [])]
        groups = [("all calls", cs), ("excluding cap hits", [c for c in cs if c.get("stop_reason") not in TRUNCATED_STOPS]),
                  ("only live (not cached)", [c for c in cs if not c.get("cached")])]
        for g in sorted({call_group(c) for c in cs}):
            groups.append((f"purpose: {g}", [c for c in cs if call_group(c) == g]))
        for label, sub in groups:
            s = latency_summary(sub)
            if s["n"]:
                lrows.append([m, label, s["n"], _fmt(s["mean"]), _fmt(s["median"]), _fmt(s["min"]), _fmt(s["max"]),
                              _fmt(s["sum"], 0), _fmt(s["out_tokens_mean"] if isinstance(s["out_tokens_mean"], float) else float(s["out_tokens_mean"]), 0),
                              _fmt(s["tok_per_s"])])
    L += _table(["Method", "Calls", "n", "Mean s", "Median s", "Min s", "Max s", "Sum s", "Mean output tokens",
                 "Output tokens/s"], lrows) + [""]

    # 6. HumanEval/32
    ws32 = next((w for w in order if cells[w]["M0"]["cut_id"] == "HumanEval/32"), None)
    if ws32:
        d = cells[ws32]
        st = {m: d[m]["final"]["mutant_status"] for m in METHODS}
        names = sorted(st["M0"], key=_mutant_sort_key)
        k = {m: {n for n in names if is_killed(st[m][n])} for m in METHODS}
        groups = [
            ("Killed by M0, killed by neither M1 nor M2", [n for n in names if n in k["M0"] and n not in k["M1"] and n not in k["M2"]]),
            ("Killed by M0 and by only one of M1/M2", [n for n in names if n in k["M0"] and ((n in k["M1"]) != (n in k["M2"]))]),
            ("Killed by nobody (M0, M1, M2)", [n for n in names if not any(n in k[m] for m in METHODS)]),
            ("Killed by M1 or M2 but not by M0", [n for n in names if n not in k["M0"] and (n in k["M1"] or n in k["M2"])]),
        ]
        L += ["## 6. HumanEval/32: diffs of mutants M0 kills but M1/M2 do not, and of those nobody kills", "",
              "Counts: " + "; ".join(f"{t}: {len(g)}" for t, g in groups) + ".", ""]
        for title, g in groups:
            if not g:
                continue
            L += [f"### {title} ({len(g)})", ""]
            for n in g:
                tag = " (targeted by M2)" if n in d["M2"].get("targeted", {}) else ""
                L += [f"**{short_id(n)}**{tag} — M0 {st['M0'][n]}, M1 {st['M1'][n]}, M2 {st['M2'][n]}", "",
                      "```diff", all_diffs[ws32][n].rstrip(), "```", ""]

    # 7. kill attempts
    L += ["## 7. Every M2 kill attempt", "",
          "From the M2 cells' test records and the kill / repair call logs. Diff = the text sent in the kill "
          "prompt. Validation per attempt as logged (`missed_target` = passes on the original, passes on the "
          "target mutant too). \"Feedback\" = the rejection reason the repair request carried between its "
          "<error> tags. \"Kept\" = the attempt whose code is byte-identical to the file saved in the suite "
          "(after the logged rename, if any).", ""]
    summary = Counter()
    for ws in order:
        m2 = cells[ws]["M2"]
        rows = kill_attempts(m2, calls.get((ws, "M2"), []), out / "suites" / ws / m2["cell"])
        L += [f"### {m2['cut_id']} ({len(rows)} targets, stop: {m2['stop_reason']})", ""]
        for r in rows:
            summary[(r["status"], len(r["steps"]))] += 1
            L += [f"#### {m2['cut_id']} · round {r['round']} · target {short_id(r['target'])} (test seq {r['seq']})", "",
                  "```diff", (r["diff"] or "(diff not found in the prompt)").rstrip(), "```", "",
                  f"Model analysis (kill call {r['steps'][0]['call_seq'] if r['steps'] else '—'}): "
                  f"{(r['analysis'] or '—').strip()}", ""]
            for st in r["steps"]:
                head = (f"Attempt {st['attempt']} — call {st['call_seq']} ({st['purpose']}), "
                        f"{st['output_tokens']} output tokens, stop `{st['stop_reason']}`")
                L += [f"**{head}**", ""]
                if st["feedback"] is not None:
                    L += [f"Feedback sent: \"{st['feedback']}\"", ""]
                L += ["```python", (st["test_code"] or "(no parsed code)").rstrip(), "```", "",
                      f"Validation: `{st['status']}`" + (f" — {st['reason']}" if st["reason"] else ""), ""]
            kept = "none" if r["kept_attempt"] is None and not r["final_name"] else (
                f"attempt {r['kept_attempt']}" if r["kept_attempt"] is not None else "not matched to an attempt")
            nxt = r["next"]
            nxt_text = ("no further call in this cell (stop: " + m2["stop_reason"] + ")" if nxt is None else
                        f"call {nxt['call_seq']} ({nxt['purpose']}"
                        + (f", target {short_id(nxt['target'])}" if nxt["target"] else "") + ")")
            L += [f"Outcome: **{r['status']}**; kept: {kept}"
                  + (f" as `{r['final_name']}.py`" if r["final_name"] else "")
                  + f"; target in the final M2 run: {r['target_final']}. Next: {nxt_text}.", ""]
    L += ["Summary over all targets (record status, number of attempts): "
          + "; ".join(f"{st} with {n} attempt(s): {v}" for (st, n), v in sorted(summary.items())) + ".", ""]

    # 8. comparison with an earlier pilot
    if compare is not None:
        prev = load_cells(compare)
        prev_calls = {(ws, m): load_calls(base, c) for ws, d in prev.items() for m, c in d.items() if m != "M0"}
        cur_v, prev_v = validity_by_purpose(cells), validity_by_purpose(prev)
        L += [f"## 8. Comparison with `{compare.relative_to(base)}` (same tasks, same seed)", "",
              "Validity per method and generating purpose, from the test records of both pilots. Valid = passes "
              "on the original (for kill tests, a test that misses its target is valid). First = as generated; "
              "final = after the repair step (r = 1). For kill tests also: kills its target.", ""]
        keys = sorted({(r["method"], r["origin"]) for r in cur_v + prev_v})
        vrows = []
        for k in keys:
            a = next((r for r in prev_v if (r["method"], r["origin"]) == k), None)
            b = next((r for r in cur_v if (r["method"], r["origin"]) == k), None)
            def cell(r, f):
                return _pct(r[f], r["tests"]) if r and f in r else "—"
            vrows.append([k[0], k[1], a["tests"] if a else 0, b["tests"] if b else 0,
                          cell(a, "first_valid"), cell(b, "first_valid"), cell(a, "final_valid"), cell(b, "final_valid"),
                          cell(a, "first_kills"), cell(b, "first_kills"), cell(a, "final_kills"), cell(b, "final_kills")])
        L += _table(["Method", "Purpose", "Tests (prev)", "Tests (this)", "First valid (prev)", "First valid (this)",
                     "Final valid (prev)", "Final valid (this)", "First kills target (prev)",
                     "First kills target (this)", "Final kills target (prev)", "Final kills target (this)"], vrows)
        pa_rows = purpose_rows({m: [c for (ws, mm), cs in sorted(prev_calls.items()) if mm == m for c in cs]
                                for m in ("M1", "M2")})
        pb_rows = purpose_rows(by_method)
        L += ["", "Truncated calls and unfilled placeholders per purpose (call records of the final cells; "
              "Cap = output cap logged with the calls):", ""]
        pk = sorted({(r["method"], r["purpose"]) for r in pa_rows + pb_rows})
        trows = []
        for k in pk:
            a = next((r for r in pa_rows if (r["method"], r["purpose"]) == k), None)
            b = next((r for r in pb_rows if (r["method"], r["purpose"]) == k), None)
            def f(r, key):
                if r is None:
                    return "—"
                return ", ".join(map(str, r[key])) or "—" if key == "caps" else r[key]
            trows.append([k[0], k[1], f(a, "calls"), f(b, "calls"), f(a, "caps"), f(b, "caps"),
                          f(a, "truncated"), f(b, "truncated"),
                          f"{f(a, 'placeholder_tests')} of {f(a, 'tests')}" if a else "—",
                          f"{f(b, 'placeholder_tests')} of {f(b, 'tests')}" if b else "—"])
        L += _table(["Method", "Purpose", "Calls (prev)", "Calls (this)", "Cap (prev)", "Cap (this)",
                     "Truncated (prev)", "Truncated (this)", "Placeholder tests (prev)", "Placeholder tests (this)"],
                    trows) + [""]
        mrows = []
        for ws in order:
            if ws in prev:
                mrows.append([cells[ws]["M0"]["cut_id"],
                              *(ms_text(prev[ws][m]["final"]["n_killed"], prev[ws][m]["final"]["n_mutants"]) + " → "
                                + ms_text(cells[ws][m]["final"]["n_killed"], cells[ws][m]["final"]["n_mutants"])
                                for m in ("M1", "M2")),
                              f"{prev[ws]['M2']['llm']['calls']} → {cells[ws]['M2']['llm']['calls']}"])
        L += ["Final MS (prev → this):", ""]
        L += _table(["Task", "M1", "M2", "M2 calls"], mrows) + [""]
    return "\n".join(L).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--out", type=Path, required=True, help="pilot output dir, e.g. results/m5_pilot_small")
    ap.add_argument("--compare-with", type=Path, default=None,
                    help="an earlier pilot dir over the same tasks (adds section 8)")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    base = args.config.resolve().parent
    out = args.out.resolve()
    compare = args.compare_with.resolve() if args.compare_with else None
    text = build(base, out, base / cfg.paths.workspaces / "humaneval", compare)
    target = out / "analysis.md"
    old = target.read_text(encoding="utf-8") if target.exists() else ""
    if MANUAL_MARKER in old:   # hand-written review below the marker survives regeneration
        text = text.rstrip() + "\n\n" + old[old.index(MANUAL_MARKER):]
    target.write_text(text, encoding="utf-8")
    print(f"wrote {out / 'analysis.md'} ({len(text.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
