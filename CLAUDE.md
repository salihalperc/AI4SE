# Mutation-Guided LLM Unit Test Generation (COM4541, Project #27)

Course project for AI-Assisted Software Engineering (Ankara University). The midterm report
(`docs/Midterm_Report.pdf`) defines the method; this repo implements and evaluates it.
Final deliverables: working code, experiment results, an IEEE conference paper, a live demo.

## Research questions (from the report, Section VIII-H)
- RQ1: Does mutation feedback (M2) raise the mutation score over the LLM-only baseline (M1) under the same budget?
- RQ2: What share of generated tests is valid, and how much does the repair step raise it?
- RQ3: How do the open and the closed model differ in mutation score and cost per killed mutant?
- RQ4: Do HumanEval results carry over to real-world modules? (dropped, D38: future work)

## Methods compared on the same code under test (CUT)
- M0: human-written tests (HumanEval `check()` converted to pytest; existing tests of real modules).
- M1: LLM-only baseline. Model sees function source + docstring, never sees mutants.
- M2: mutation-guided loop (this project):
  1. initial suite exactly as M1
  2. run mutmut, collect surviving mutants
  3. for each survivor (max k per round): send original code + mutant diff + current tests, ask for ONE test
     that passes on the original and fails on that mutant
  4. validate: parses, passes AST safety filter, passes on original, fails on targeted mutant
  5. on failure: feed the error back, retry at most r times
  6. add accepted tests, repeat from 2 until no survivors or budget B exhausted
- M3 (optional, HumanEval only): Pynguin. (dropped, D38: future work)

## Fixed experimental rules
Decisions D1-D40 (D1-D14 2026-11-11, D15-D22 2026-12-03, D23-D25 2026-12-11, D26-D28 2026-12-12, D29-D30
2026-12-16, D31-D34 2026-12-18, D35-D38 2026-12-22, D39 2026-12-23, D40 2026-12-26) override the midterm report where they differ; reasons are in
`docs/STATUS.md` ("Decisions and deviations from the midterm report"). All values live in config.yaml.
- D1: Same budget B of LLM calls per CUT for M1 and M2, and **every call counts, including repair calls**.
  B = 15, k = 2, r = 1.
- D2: M1 gets the same validation (AST filter + pass-on-original) and the same repair loop as M2; failing
  tests are dropped individually. Log first-attempt validity and post-repair validity per test (RQ2).
- D3: A test that passes on the original but misses its target mutant is kept and logged as "missed target".
- D4: Survivors are picked seeded-random; mutmut is re-run once per M2 round, not after every test.
- D5: Accept the HumanEval ceiling effect; analysis also reports the subsets "M0 MS < 100%" and
  "CUTs with >= N mutants" (N = `analysis.min_mutants_N` = 10, chosen from the census). CUTs with zero
  mutants are excluded from MS comparisons and reported as a count.
- D6 (sampling part replaced by D16): the same prompts for both models; each configuration runs with
  seeds 1, 2, 3. The seed is passed to Ollama; Anthropic has no seed parameter, which is logged.
- D15: converted M0 tests whose check uses unseeded `random` (HumanEval/38, /50, /53) start with
  `random.seed(0)` (`subjects.humaneval.m0_random_seed`).
- D16: no temperature is sent to either model (`generation.temperature: null`): both run at their
  provider's default sampling. Log what each API reports about its defaults (Ollama `/api/show`
  parameters; Anthropic reports none) and the documented defaults (`models.*.documented_sampling_defaults`). Reported as a deviation from D6 and a threat to validity.
- D17: thinking disabled for the closed model (`models.closed.thinking: disabled`). "Thinking enabled" is a
  possible small ablation later.
- D18: M2 targets each surviving mutant at most once (+ r repairs; `generation.max_targets_per_mutant: 1`)
  and also stops when every survivor has been targeted.
- D19: M1 always spends the whole budget B (it has no stop signal that does not use mutants).
- D20: 5 tests requested per M1 call (`generation.tests_per_call: 5`).
- D21: output cap 2048 tokens for both models (`num_predict`, `max_tokens`); LLM request timeout 600 s.
- D22: per-call seed = `run_seed * 1000 + call_seq`; run seeds stay 1, 2, 3.
- D23: the four task templates (m1_suite, m1_more, m2_kill_mutant, repair; now `*_v3`) show the same example
  structure, including the `from solution import <entry_point>` line. No other new rules. v2 stays in git history.
- D24: an answer that stops at the output cap (`done_reason=length` / `max_tokens`) gets **no format repair**.
  It counts toward B, is logged as `truncated`, and the generator moves on (M1: next "more" call; M2: next
  target). Same for both providers and both methods.
- D25 (approved 2026-12-11): output cap per call purpose, same for both models (`generation.output_caps`):
  m1 suite / m1 more 2048, m2 kill 1024, repair 512; a format repair uses the cap of the call it repairs.
  Set at ~4-5x the max observed in the v2 open-model pilot; re-check after the v3 pilot and the first Haiku
  calls (if any non-degenerate answer is cut off, raise the cap for that purpose).
- D26 (2026-12-12, M2 only): concrete missed-target feedback. a) `m2_kill_mutant_v4` adds: "The mutant survives
  every current test, so no input that appears in the current tests can distinguish it. Use a new input that
  reaches the changed line and makes the result differ." b) the repair after a missed target names the
  entry-point calls of the missed test (read with `ast`, max 5, long args shortened; no extra execution):
  "Your test passed on the mutant too: <calls> give the same result on the original and the mutant. Choose a
  different input that reaches the changed line and makes its outcome differ." Generic text if no call is found.
  The repair after `missed_target` stays (r = 1).
- D27 (2026-12-12): equal budget use. When every survivor has been targeted (D18) and calls are left, M2 spends
  the rest of B on M1-style "more" calls (same template, same validation). Every call/test logs its phase
  (initial / targeting / fallback_more); the MS measured when targeting ended is recorded (`targeting_end`), so
  the report shows "MS at end of targeting" and "MS at end of budget". Stop reasons stay logged. With no
  survivors at all, M2 stops (no fallback).
- D28 (2026-12-12): float tolerance line in all four task templates (`*_v4`): "If the function returns a float,
  compare with a tolerance (abs(result - expected) < 1e-6), never with ==."
- D29 (approved 2026-12-16): output caps raised because the pre-registered D25 rule fired (4 non-degenerate answers
  cut in the v4 pilot, seed 1; longest uncut more_suite answers 2001/2014 of 2048): suite (m1 suite + m1 more) 4096,
  repair 1024, kill stays 1024; same for both models.
- D30 (pre-registered 2026-12-16, before any main run): RQ1 primary metric = final MS per CUT (as in the midterm
  report). Secondary = area under the MS-vs-calls curve, computed AFTER the run from per-call suites reconstructed
  from the saved test records (kept files + call_seq of each test's last request) and evaluated with mutmut in a
  fresh dir; generation is not affected.
- D31 (2026-12-18): kill-call output cap 4096 for both models (D25 rule fired on Haiku: 6/11 kill answers cut, all
  non-degenerate). Repair stays 1024, suite 4096.
- D32 (2026-12-18): stop reason `refusal` is handled like truncation (D24): counts toward B, logged as `refused`,
  no format repair, the generator moves on. Refusal counts are reported per purpose and model.
- D33 (2026-12-18, updated the same day 3.50 -> 4.00): spend cap for the main closed-model run =
  `spending.experiment_max_cost_usd` 4.00 per output dir
  (pilots keep `spending.max_cost_usd` 1.00).
- D34 (pre-registered 2026-12-18, before any main run): S65 = census CUTs with MS(M0) < 1 and >= 10 mutants, minus
  the dev set. Closed model (claude-haiku-5-5): S65 x seeds 1,2,3 x {M1, M2}. Open model (qwen2.5-coder:7b):
  S20 = 20 CUTs drawn from S65 with random.Random(20261218).sample, x seeds 1,2,3 x {M1, M2}. M0 for all of S65.
  Selection in `results/experiment/selection.json` (committed before any run). RQ1 on S65 (closed) and S20 (open);
  RQ3 paired on S20.
- D35 (2026-12-22): in M7, every final suite of every cell is re-evaluated with mutmut on a quiet machine. Any MS
  mismatch with the stored value is reported as a deviation, and the re-evaluated value is used.
- D36 (2026-12-22): HumanEval_39 is excluded from the closed-model main analysis for ALL methods and seeds
  (S65 -> S64). Its mutation analysis cannot complete within the machine's resources: one hanging mutant grows to
  tens of GB within mutmut's per-mutant timeout. The exclusion rests on infrastructure, not on any MS value. Its
  existing cell files are kept and listed in the report with the reason (memory-pressure artefacts: false kill of
  mutant 25, segfault of mutant 35). It is not in S20, so the open model and RQ3 stay on S20. Runner options
  `--exclude-cuts <ids...>` (those CUTs are not planned, created or counted as done) and `--mutmut-max-children N`
  (this invocation only) stay, defaults unchanged, recorded per invocation in manifest.json. There is no
  `--mutmut-timeout`.
- D37 (pre-registered 2026-12-22, after closed_main finished, before any closed_main result was analysed and before
  the open main run): statistics.
  - RQ1/RQ3 tests: two-sided paired Wilcoxon signed-rank on per-CUT means over seeds 1-3, `zero_method="pratt"`,
    alpha 0.05.
  - Effect size: matched-pairs rank-biserial correlation with a bootstrap 95% CI (fixed seed).
  - Holm within each family. RQ1 family (4) = {M2 vs M1 closed on S64, M2 vs M1 open on S20, the same two on MS
    without E}. RQ3 family (2) = {closed vs open M2 on S20, closed vs open M1 on S20}. Comparisons with M0 are
    descriptive only.
  - Primary metric final MS (D30); secondary AUC of MS-vs-calls (outside both families); E per D8, computed after
    the D35 re-evaluation.
  - Implementation details (bootstrap settings, Pratt ranks in the effect size, undefined MS) are in STATUS.md, "D37".
- D38 (2026-12-22): scope cut for the deadline (Saturday 2026-12-26). The real-world modules of M9 (RQ4) and Pynguin
  (M3) are dropped and reported as future work. The live demo replays a recorded run step by step, offline (M9-lite,
  Thursday 2026-12-24). Until the open-model runs (open_main, seeds 1-3) are finished: no change under `src/` or to
  `config.yaml`, and no Ollama use outside those runs.
- D39 (2026-12-23): Ollama's HTTP 500 "token repeat limit reached" is handled like an answer cut at the output cap
  (D24): counts toward B, logged as `truncated` with `stop_reason: "repeat_limit"`, no format repair, no retry, the
  generator moves on. Its token counts are unknown (null), so the cell's token totals are a lower bound. Every other
  HTTP error stays fatal. Authorised exception to the D38 freeze.
- D40 (2026-12-26, after all runs): the AST filter also blocks the attribute names under which an allowed module exposes
  a module outside the allowlist (`typing.sys`, `collections._sys`, `re.enum`, ...; `validation.blocked_attributes`).
- Paid runs: `spending.max_cost_usd` is a hard cap per output dir (all invocations). Every paid request is written
  as `pending` to `<out>/spend.jsonl` before it is sent and `completed`/`failed` after; unfinished requests count
  at their worst case. The pilot needs `--i-approve-paid-call` and prints the estimate first.
- Development set: HumanEval/64, /32, /96 (prompts were tuned on them). Excluded from S65 and S20 (D34); the
  pilots on them are reported separately. Prompts are frozen after the v4 pilot.
- D7: mutmut status mapping: killed / timeout / segfault / suspicious -> killed (timeout and suspicious
  also reported separately); no_tests -> survived.
- D8: Mutation score MS = K / (M - E). E = "possibly equivalent" = mutants that survive every suite from
  every method (including M0), computed **only at analysis time** over all final runs. Report MS with and
  without them.
- D9: Calls and tokens per killed mutant for both models; dollar cost only for the closed model.
- D10: Real-world CUT unit = function; selection rule decided in M9. (not used, D38)
- D11: AST filter = import allowlist (pytest, solution, math, re, itertools, functools, collections,
  string, typing, decimal, fractions) + block dunder access, getattr with dunder strings, open, eval, exec,
  compile, __import__. The sandbox remains the real security boundary.
- D12: Ollama num_ctx set explicitly (16384); log prompt/response tokens and warn near the limit.
- D13: Python 3.11 (create the venv with `python3.11`; the machine default `python3` is 3.15).
- D14: mutmut==3.8.1; single-mutant checks run pytest in `mutants/` with `MUTANT_UNDER_TEST=<name>`
  passed explicitly through the sandbox env. Fall back to a fresh mutants dir per evaluation if mutmut's
  result caching proves unreliable.
- Metrics: mutation score (primary), line + branch coverage (coverage.py), test validity rate,
  flakiness (3 reruns), LLM calls, input/output tokens, wall-clock time, cost per killed mutant.
- Statistics: per-CUT paired Wilcoxon signed-rank test (alpha 0.05) + effect size; details fixed in D37.

## Hard rules for the coding agent
1. **No invented numbers.** Every number in results, tables, figures or docs must come from a file the
   code wrote under `results/`. If something is unknown, write TBD and say so.
2. **Never hardcode results** in scripts, tests or docs. Tests must check behaviour, not compare a value
   with itself.
3. **Stop after each milestone** in `docs/PROMPTS.md`, show files changed + test output, and wait.
4. **Spending:** never call the closed (paid) API without my explicit go-ahead for that run. Before a paid
   run, print the estimated number of calls and tokens. Default provider for development is Ollama.
5. **Secrets** only in `.env` (git-ignored). Never print API keys.
6. **Generated tests are untrusted code.** Always run them through the AST filter and in a subprocess with
   a timeout, a temp working directory, and no network-related env vars. Never `exec()` them in-process.
7. **Log everything for the course Drive:** every prompt, raw model output, parsed DTO, validation result
   and token count goes to `results/runs/<run_id>/*.jsonl`.
8. Verify tool CLIs (mutmut, Pynguin, Ollama) with `--help` / docs before scripting them; do not assume
   flags from memory. Pin every dependency with `==`.
9. Keep `docs/STATUS.md` updated at the end of each milestone (done, open items, decisions).

## Layout (target)
```
ai4se/
├── CLAUDE.md, README.md, pyproject.toml, requirements.txt, requirements.lock, config.yaml, .env.example
├── docs/        Midterm_Report.pdf, PROMPTS.md, STATUS.md, SRS.md, SDD.md (Mermaid diagrams)
├── src/mgtg/
│   ├── subjects/     humaneval.py, realworld.py      -> per-CUT workspaces
│   ├── mutation/     runner.py (mutmut wrapper), score.py
│   ├── llm/          base.py, ollama_client.py, anthropic_client.py, dto.py, prompts/
│   ├── validate/     ast_filter.py, sandbox.py, checks.py
│   ├── generators/   m1_baseline.py, m2_mutation_guided.py
│   ├── experiment/   runner.py, metrics.py, coverage_tool.py, selection.py (D34), posthoc.py (D30)
│   └── analysis/     stats.py, figures.py, tables.py
├── tests/       unit tests for our own code (target >= 80% coverage)
├── workspaces/  generated per-CUT dirs (git-ignored)
└── results/     runs/, tables/, figures/ (raw logs git-ignored, summaries kept)
```

## Course jury rubric (final grade) — keep in mind
- Architecture & SDLC docs (25%): SRS/SDD in IEEE 830 spirit, Mermaid/UML diagrams.
- Prompt engineering & integration (20%): structured output with Pydantic DTOs, few-shot/CoT where useful.
- Security (20%): AST static filter, sandboxed execution, prompt-injection awareness.
- Testing (20%): >= 80% coverage of our own code, mutation testing (mutmut) of our own core modules.
- SPACE metrics & live defense (15%): efficiency metrics reported; a live demo must run.
