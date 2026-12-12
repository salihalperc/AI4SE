"""M2: mutation-guided loop (CLAUDE.md, M2 steps 1-6; D1, D3, D4, D18).

  1. initial suite exactly as M1 (`m1_baseline.initial_suite`, same prompt and seed);
  2. run mutmut on the current suite (fresh temp dir, once per round, D4/D14), collect survivors;
  3. pick up to k survivors seeded-random among those not yet targeted `max_targets_per_mutant` times
     (D18). Before prompting for the 2nd..k-th pick, the tests added earlier in the same round are run
     against it; if they already kill it, no call is spent on it;
  4. per pick: `m2_kill_mutant_v4` (code + mutant diff + current tests) -> one test, validated by the
     shared pipeline (static, passes on original, fails on the target);
  5. on failure: up to r repair calls with the error fed back (a missed target names the calls that gave
     the same result, D26b); a test that passes on the original but misses its target is kept (D3,
     "accepted_missed_target");
  6. repeat from 2 until there are no survivors, every survivor has been targeted, or B is used up.
D27: if targeting ends because every survivor has been targeted and calls are left, the rest of B goes to
M1-style "more" calls (`m1_baseline.more_tests`: same template, same validation), phase `fallback_more`.
With no survivors at all the loop stops there (MS is already 1 on the measured mutants). The MS measured
when targeting ended is recorded (`targeting_end`), so both "MS at end of targeting" and "MS at end of
budget" can be reported. The final suite is then evaluated by a fresh mutmut run, as for M1.
"""

from __future__ import annotations

import random
import time
from typing import Any

from mgtg.generators.common import GenContext, Target, cell_summary, score_run, solution_code, unparsed_status
from mgtg.generators.m1_baseline import initial_suite, more_tests
from mgtg.llm.dto import KillMutantResponse
from mgtg.llm.prompts import KILL_PROMPT, load_prompt
from mgtg.mutation.runner import run_tests_on_mutant

METHOD = "M2"


def survivor_rng(seed: int, cut_id: str) -> random.Random:
    """Seeded RNG for survivor picks (D4). A string seed is hashed with SHA-512 by `random`, so the
    sequence does not depend on PYTHONHASHSEED."""
    return random.Random(f"m2-survivors|{seed}|{cut_id}")


def pick_survivors(survivors: list[str], targeted: dict[str, int], max_targets: int, k: int,
                   rng: random.Random) -> list[str]:
    candidates = sorted(s for s in survivors if targeted.get(s, 0) < max_targets)
    return rng.sample(candidates, min(k, len(candidates)))


def run_m2(ctx: GenContext) -> dict[str, Any]:
    start = time.monotonic()
    ctx.create_suite_dir()
    initial_suite(ctx)
    tpl = load_prompt(KILL_PROMPT)
    code = solution_code(ctx.workspace)
    rng = survivor_rng(ctx.settings.seed, ctx.cut_id)
    targeted: dict[str, int] = {}
    rounds: list[dict[str, Any]] = []
    stop = "budget_exhausted"
    targeting_end: dict[str, Any] | None = None    # D27: MS measured when targeting ended

    ctx.phase = "targeting"
    while ctx.budget.remaining > 0:
        run = ctx.mutmut()
        rnd: dict[str, Any] = {"round": len(rounds) + 1, "mutmut_status": run.status, "n_tests": len(ctx.accepted),
                               "calls_used_before": ctx.budget.used}
        rounds.append(rnd)
        if run.status == "no_mutants":
            stop = "no_mutants"
            break
        if run.status != "ok":
            stop = f"mutmut_{run.status}"
            rnd["output_tail"] = run.output_tail[-1500:]
            break
        survivors = sorted(m.name for m in run.survivors())
        rnd.update(n_mutants=len(run.mutants), n_survivors=len(survivors))
        if not survivors:
            stop = "no_survivors"
            targeting_end = _targeting_end(ctx, stop, run, "round mutmut run")
            break
        picks = pick_survivors(survivors, targeted, ctx.settings.max_targets_per_mutant, ctx.settings.k, rng)
        rnd["picks"] = picks
        if not picks:
            stop = "all_survivors_targeted"
            targeting_end = _targeting_end(ctx, stop, run, "round mutmut run")
            break
        by_name = run.by_name()
        added: list[str] = []
        rnd["skipped_already_killed"] = []
        for name in picks:
            if ctx.budget.remaining < 1:
                break
            if added:
                check = run_tests_on_mutant(ctx.workspace, added, run.mutated_source, name,
                                            ctx.settings.test_timeout_s)
                if check.status in ("failed", "timeout"):
                    rnd["skipped_already_killed"].append(name)
                    continue
            targeted[name] = targeted.get(name, 0) + 1
            target = Target(name=name, diff=by_name[name].diff, mutated_source=run.mutated_source)
            msgs = tpl.render(allowed_imports=ctx.settings.allowed_imports, entry_point=ctx.entry_point,
                              code=code, mutant_diff=target.diff, current_tests=ctx.current_tests_text())
            res = ctx.call(msgs, KillMutantResponse, purpose="kill_mutant", prompt=tpl,
                           context={"target_mutant": name, "round": rnd["round"]})
            seq = ctx.call_seq
            if res.parsed is None:
                ctx.record_unparsed_call("kill", seq, res.error or "", target, status=unparsed_status(res))
                continue
            ctx.logger.log("analysis", {"cell": ctx.label, "cut_id": ctx.cut_id, "target_mutant": name,
                                        "call_seq": seq, "analysis": res.parsed.analysis})
            rec = ctx.process_test(res.parsed.test, msgs, res.raw_texts[-1], "kill", seq, target)
            if rec.file:
                added.append(rec.file)

    fallback_calls = 0
    if stop == "all_survivors_targeted":           # D27: spend the rest of B like M1
        ctx.phase = "fallback_more"
        before = ctx.budget.used
        while ctx.budget.remaining > 0:
            more_tests(ctx)
        fallback_calls = ctx.budget.used - before

    for rnd in rounds:
        ctx.logger.log("rounds", {"cell": ctx.label, "cut_id": ctx.cut_id, **rnd})
    final = score_run(ctx.mutmut(), ctx.settings.status_mapping)
    if targeting_end is None:                      # targeting ran until B (or mutmut failed): same suite as final
        targeting_end = {"reason": stop, "calls_used": ctx.budget.used, "n_tests": len(ctx.accepted),
                         "measured_by": "final mutmut run",
                         **{k: final.get(k) for k in ("ms", "n_killed", "n_mutants")}}
    ctx.logger.log("phases", {"cell": ctx.label, "cut_id": ctx.cut_id, "targeting_end": targeting_end,
                              "fallback_calls": fallback_calls, "calls_per_phase": dict(ctx.phase_calls)})
    summary = cell_summary(ctx, METHOD, stop, time.monotonic() - start, final,
                           extra={"rounds": rounds, "targeted": targeted, "targeting_end": targeting_end,
                                  "fallback_calls": fallback_calls})
    ctx.logger.log("cells", {k: v for k, v in summary.items() if k != "test_records"})
    return summary


def _targeting_end(ctx: GenContext, reason: str, run, measured_by: str) -> dict[str, Any]:
    """D27: the MS of the suite at the moment targeting ended, from the mutmut run that measured it."""
    sc = score_run(run, ctx.settings.status_mapping)
    return {"reason": reason, "calls_used": ctx.budget.used, "n_tests": len(ctx.accepted), "measured_by": measured_by,
            **{k: sc.get(k) for k in ("ms", "n_killed", "n_mutants")}}
