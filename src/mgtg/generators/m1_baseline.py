"""M1: LLM-only baseline. The model sees the function source and docstring, never mutants.

Algorithm (CLAUDE.md, D1, D2):
  1. initial call: `m1_suite_v4` asks for `tests_per_call` tests (identical to M2 step 1);
  2. while calls are left: `m1_more_v4` shows the tests kept so far and asks for `tests_per_call`
     additional tests, again without any mutant information;
  3. every test goes through the shared validation + repair pipeline (generators/common.py), and every
     call (generation, repair, format repair) counts toward B.
M1 has no stopping signal of its own, so it always spends the whole budget (D19).
"""

from __future__ import annotations

import time
from typing import Any

from mgtg.generators.common import GenContext, score_run, cell_summary, solution_code, unparsed_status
from mgtg.llm.dto import TestSuiteResponse
from mgtg.llm.prompts import MORE_PROMPT, SUITE_PROMPT, load_prompt

METHOD = "M1"


def initial_suite(ctx: GenContext, origin: str = "initial") -> None:
    """One `m1_suite_v4` call plus validation/repair of each test. Shared by M1 and M2 (step 1)."""
    tpl = load_prompt(SUITE_PROMPT)
    msgs = tpl.render(allowed_imports=ctx.settings.allowed_imports, entry_point=ctx.entry_point,
                      code=solution_code(ctx.workspace), n_tests=str(ctx.settings.tests_per_call))
    _suite_call(ctx, tpl, msgs, origin)


def _suite_call(ctx: GenContext, tpl, msgs, origin: str) -> None:
    res = ctx.call(msgs, TestSuiteResponse, purpose=f"{origin}_suite", prompt=tpl)
    seq = ctx.call_seq
    if res.parsed is None:
        ctx.record_unparsed_call(origin, seq, res.error or "", status=unparsed_status(res))
        return
    for test in res.parsed.tests:
        ctx.process_test(test, msgs, res.raw_texts[-1], origin, seq)


def more_tests(ctx: GenContext) -> None:
    tpl = load_prompt(MORE_PROMPT)
    msgs = tpl.render(allowed_imports=ctx.settings.allowed_imports, entry_point=ctx.entry_point,
                      code=solution_code(ctx.workspace), n_tests=str(ctx.settings.tests_per_call),
                      current_tests=ctx.current_tests_text())
    _suite_call(ctx, tpl, msgs, "more")


def run_m1(ctx: GenContext) -> dict[str, Any]:
    """Generate the M1 suite into <workspace>/gen/<run_id>/<label>/ and return the cell summary (with final MS)."""
    start = time.monotonic()
    ctx.create_suite_dir()
    initial_suite(ctx)
    ctx.phase = "more"
    while ctx.budget.remaining > 0:
        more_tests(ctx)
    final = score_run(ctx.mutmut(), ctx.settings.status_mapping)
    summary = cell_summary(ctx, METHOD, "budget_exhausted", time.monotonic() - start, final)
    ctx.logger.log("cells", {k: v for k, v in summary.items() if k != "test_records"})
    return summary
