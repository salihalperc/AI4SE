"""Per-cell metrics of the main experiment (M6), measured after a cell's suite is final.

Nothing here feeds back into generation: the generators have finished before any metric is taken.
For every cell (M0, M1, M2):
- final MS, raw (killed / all mutants; D7 mapping) and the full per-mutant statuses. E (possibly equivalent
  mutants, D8) is computed only in M7, over all final runs;
- line and branch coverage of the final suite on solution.py (`coverage_tool.measure`);
- flakiness: the final suite is run `validation.flaky_reruns` times on the original code; a test is flaky if its
  outcome differs between runs; tests that fail in every run are counted separately;
For M1/M2 cells also (from the cell summary and its `llm_calls.jsonl`):
- validity: first attempt and after repair (counts and rates over generated tests, RQ2);
- calls per phase, budget units, live vs cache-replayed calls, input/output tokens;
- wall clock: measured (live) and cache-inclusive (`uncached_equivalent_s`: cache hits at their logged latency);
- refusals (D32) and truncations (D24), each per call purpose;
- dollar cost (closed model only): the ledger's `completed` cost of every live call of the cell, joined by
  `provider_meta.spend_id` (cache replays cost nothing);
- calls and tokens per killed mutant (D9); None when nothing was killed.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from mgtg.experiment import coverage_tool
from mgtg.llm.base import REFUSAL_STOP_REASONS, TRUNCATED_STOP_REASONS
from mgtg.validate.sandbox import run_pytest


def load_calls(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def ledger_records(spend_path: Path) -> list[dict]:
    """All records of `<out>/spend.jsonl` ([] if absent). A line cut by a crash is skipped."""
    if not spend_path.exists():
        return []
    out = []
    for line in spend_path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def ledger_costs(spend_path: Path) -> dict[str, dict]:
    """Ledger id -> its `completed` record (tokens and cost)."""
    return {r["id"]: r for r in ledger_records(spend_path) if r.get("event") == "completed"}


def flakiness(workspace: Path, test_paths: list[str], reruns: int, timeout_s: float, max_file_bytes: int,
              runner=run_pytest) -> dict[str, Any]:
    """Run the suite `reruns` times on the original. Flaky = outcome differs between runs."""
    if not test_paths:
        return {"runs": 0, "n_tests": 0, "flaky_tests": [], "n_flaky": 0, "always_failing": [], "n_always_failing": 0}
    per_run: list[dict[str, str]] = []
    statuses = []
    for _ in range(reruns):
        run = runner(workspace, test_paths, timeout_s=timeout_s, max_file_bytes=max_file_bytes)
        statuses.append(run.status)
        # failed and error both mean "did not pass": a switch between them is not flakiness
        per_run.append({t.nodeid: "fail" if t.outcome in ("failed", "error") else t.outcome for t in run.tests})
    ids = sorted(set().union(*per_run))
    flaky = [i for i in ids if len({r.get(i, "missing") for r in per_run}) > 1]
    failing = [i for i in ids if i not in flaky and all(r.get(i) == "fail" for r in per_run)]
    return {"runs": reruns, "run_statuses": statuses, "n_tests": len(ids), "flaky_tests": flaky,
            "n_flaky": len(flaky), "always_failing": failing, "n_always_failing": len(failing)}


def _purpose_counts(calls: list[dict], pred) -> dict[str, int]:
    return dict(sorted(Counter(c.get("purpose") or "?" for c in calls if pred(c)).items()))


def llm_metrics(cell: dict, calls: list[dict], costs: dict[str, dict] | None) -> dict[str, Any]:
    """Call, token, time, refusal, truncation and cost metrics of an M1/M2 cell (see module docstring)."""
    llm, final, t = cell["llm"], cell["final"], cell["tests"]
    live = [c for c in calls if not c.get("cached")]
    gen = t["generated"]
    out: dict[str, Any] = {
        "budget_units": cell["budget"]["calls_used"], "calls": llm["calls"], "live_calls": len(live),
        "cached_calls": llm["cached_calls"], "calls_per_phase": cell.get("calls_per_phase", {}),
        "input_tokens": llm["input_tokens"], "output_tokens": llm["output_tokens"],
        "live_input_tokens": sum(c.get("input_tokens") or 0 for c in live),
        "live_output_tokens": sum(c.get("output_tokens") or 0 for c in live),
        "tokens_unknown": llm["tokens_unknown"],
        "wall_clock_s": cell["timing"]["wall_clock_s"],
        "wall_clock_cache_inclusive_s": cell["timing"]["uncached_equivalent_s"],
        "refused_calls": sum(c.get("stop_reason") in REFUSAL_STOP_REASONS for c in calls),
        "refused_by_purpose": _purpose_counts(calls, lambda c: c.get("stop_reason") in REFUSAL_STOP_REASONS),
        "truncated_calls": sum(c.get("stop_reason") in TRUNCATED_STOP_REASONS for c in calls),
        "truncated_by_purpose": _purpose_counts(calls, lambda c: c.get("stop_reason") in TRUNCATED_STOP_REASONS),
        "validity": {
            "generated": gen, "first_attempt_valid": t["first_attempt_valid"], "final_valid": t["final_valid"],
            "first_attempt_rate": t["first_attempt_valid"] / gen if gen else None,
            "after_repair_rate": t["final_valid"] / gen if gen else None,
            "repair_calls": t["repair_calls"], "valid_after_repair": t["valid_after_repair"],
        },
    }
    if costs is not None:   # closed model: every live call must have a completed ledger entry
        ids = [(c.get("provider_meta") or {}).get("spend_id") for c in live]
        missing = sum(1 for i in ids if i not in costs)
        out["usd"] = sum(costs[i]["cost_usd"] or 0.0 for i in ids if i in costs)
        out["usd_calls_without_ledger_entry"] = missing
    killed = final.get("n_killed") or 0
    tokens = llm["input_tokens"] + llm["output_tokens"]
    out["per_killed_mutant"] = {
        "n_killed": killed,
        "calls": llm["calls"] / killed if killed else None,
        "live_calls": len(live) / killed if killed else None,
        "tokens": tokens / killed if killed else None,
        "usd": out["usd"] / killed if killed and "usd" in out else None,
    }
    return out


def cell_metrics(cell: dict, workspace: Path, test_paths: list[str], cfg, calls: list[dict] | None = None,
                 costs: dict[str, dict] | None = None, runner=run_pytest) -> dict[str, Any]:
    """All metrics of one finished cell. `test_paths` = the final suite, relative to the workspace."""
    final = cell["final"]
    v = cfg.validation
    max_bytes = v.sandbox_max_file_mb * 1024 * 1024
    suite_timeout = min(cfg.timeouts_s.mutmut_run, cfg.timeouts_s.test_run * max(1, _n_files(workspace, test_paths)))
    m: dict[str, Any] = {
        "ms": final.get("ms"), "n_mutants": final.get("n_mutants"), "n_killed": final.get("n_killed"),
        "mutmut_status": final.get("mutmut_status"), "status_counts": final.get("status_counts", {}),
        "mutant_status": final.get("mutant_status", {}),
        "coverage": coverage_tool.measure(workspace, test_paths, suite_timeout, max_bytes, runner=runner),
        "flakiness": flakiness(workspace, test_paths, v.flaky_reruns, suite_timeout, max_bytes, runner=runner),
    }
    if cell.get("method") in ("M1", "M2"):
        m.update(llm_metrics(cell, calls or [], costs))
    return m


def _n_files(workspace: Path, test_paths: list[str]) -> int:
    n = 0
    for rel in test_paths:
        p = Path(workspace) / rel
        n += len(list(p.rglob("test_*.py"))) if p.is_dir() else 1
    return n


CSV_COLUMNS = ["cut_id", "workspace", "method", "provider", "model", "seed", "stop_reason", "n_mutants", "n_killed",
               "ms", "ms_targeting_end", "line_coverage", "branch_coverage", "tests_kept", "generated",
               "first_attempt_valid", "final_valid", "first_attempt_rate", "after_repair_rate", "n_flaky",
               "n_always_failing", "budget_units", "calls", "live_calls", "cached_calls", "calls_initial",
               "calls_more", "calls_targeting", "calls_fallback_more", "input_tokens", "output_tokens",
               "wall_clock_s", "wall_clock_cache_inclusive_s", "refused_calls", "truncated_calls", "usd",
               "calls_per_killed", "tokens_per_killed", "usd_per_killed"]


def csv_row(cell: dict) -> dict[str, Any]:
    m = cell.get("metrics", {})
    va = m.get("validity", {})
    ph = m.get("calls_per_phase", {})
    pk = m.get("per_killed_mutant", {})
    te = cell.get("targeting_end") or {}
    return {
        "cut_id": cell.get("cut_id"), "workspace": cell.get("workspace"), "method": cell.get("method"),
        "provider": cell.get("provider", ""), "model": cell.get("model", ""), "seed": cell.get("seed", ""),
        "stop_reason": cell.get("stop_reason", ""), "n_mutants": m.get("n_mutants"), "n_killed": m.get("n_killed"),
        "ms": m.get("ms"), "ms_targeting_end": te.get("ms"),
        "line_coverage": m.get("coverage", {}).get("line_coverage"),
        "branch_coverage": m.get("coverage", {}).get("branch_coverage"),
        "tests_kept": len(cell.get("suite_files") or []) if cell.get("method") != "M0" else "",
        "generated": va.get("generated"), "first_attempt_valid": va.get("first_attempt_valid"),
        "final_valid": va.get("final_valid"), "first_attempt_rate": va.get("first_attempt_rate"),
        "after_repair_rate": va.get("after_repair_rate"),
        "n_flaky": m.get("flakiness", {}).get("n_flaky"), "n_always_failing": m.get("flakiness", {}).get("n_always_failing"),
        "budget_units": m.get("budget_units"), "calls": m.get("calls"), "live_calls": m.get("live_calls"),
        "cached_calls": m.get("cached_calls"), "calls_initial": ph.get("initial"), "calls_more": ph.get("more"),
        "calls_targeting": ph.get("targeting"), "calls_fallback_more": ph.get("fallback_more"),
        "input_tokens": m.get("input_tokens"), "output_tokens": m.get("output_tokens"),
        "wall_clock_s": m.get("wall_clock_s", cell.get("timing", {}).get("wall_clock_s")),
        "wall_clock_cache_inclusive_s": m.get("wall_clock_cache_inclusive_s"),
        "refused_calls": m.get("refused_calls"), "truncated_calls": m.get("truncated_calls"), "usd": m.get("usd"),
        "calls_per_killed": pk.get("calls"), "tokens_per_killed": pk.get("tokens"), "usd_per_killed": pk.get("usd"),
    }
