# Project Status

Last updated: 2026-12-26 (replay demo done, see "M9-lite"; all experiments and the M7 analysis done; AST filter gap closed, see "D40"; see also
"HumanEval_154 M1 s3").
Before: 2026-12-26 (M7 analysis code and `scripts/night.sh` written, not yet run on the real data; see "M7").
Before: 2026-12-23 (open_main seed 1 stopped at HumanEval_139 M1 by an Ollama repeat-limit abort; fixed as D39, not
resumed yet).
Before: 2026-12-22 (M8: docs, tests and coverage done, self-mutation open).
Before: 2026-12-22 (closed_main finished: 448 of 448 S64 cells. D37 pre-registers the statistics; see "D37").
Before: 2026-12-22 (closed_main stopped at 345/455 cells by a memory blowup in HumanEval_39 M1 s3. D35 is the
M7 re-evaluation of all final suites. D36 excludes HumanEval_39 from the closed-model analysis (S65 -> S64) and adds the
runner options `--exclude-cuts` and `--mutmut-max-children`; see "D35-D36").
Before: 2026-12-18 (D33 cap raised to $4.00; D31-D34 decided; D34 selection committed before any run (e105857); M6
experiment runner done, Ollama smoke run passed).

## Milestones

| Milestone | State |
|---|---|
| Prompt 0 — kick-off review | done |
| M0 — project skeleton | done (commit 17762f6) |
| M1 — HumanEval workspaces | done (e9b1032, follow-up 54c94dc) |
| M2 — mutation runner | done (86eb62d; census fce8751) |
| M3 — LLM layer | done (47d20ce) |
| M4 — validation and safety | done (eb0bf59) |
| M5 — generators M1/M2 | done: code, 3-task pilot v2 (2026-12-03 to 12-11) and v3 (2026-12-11) run and analysed; D26-D28 applied (2026-12-12); v4 pilot seeds 1-3 run (2026-12-12) and analysed (2026-12-16); prompts frozen at v4; D29/D30 approved; Haiku pilot (dev set, seed 1) run 2026-12-18 and analysed |
| M6 — experiment runner | done 2026-12-18: runner, metrics, coverage, post-hoc MS-vs-calls; Ollama smoke run (HumanEval/137, seed 1) passed. closed_main finished 2026-12-22 (S64, 448 cells); open_main finished 2026-12-25 (S20, 140 cells) |
| M7 — analysis | done 2026-12-26: run on closed_main and open_main, results in `results/analysis/m7_summary.md`; see "M7" |
| M8 — own code quality + docs | done 2026-12-26: docs, new tests, coverage report and self-mutation (98.0% over four core modules); see "M8" |
| M9 — real-world modules, Pynguin, demo | cut down by D38: only the offline replay demo, done 2026-12-26; see "M9-lite" |

## M0 — what was done

- `git init` (no commits yet).
- `pyproject.toml` (Python 3.11, src layout, pytest + coverage config).
- `requirements.txt` (direct dependencies, pinned with `==`) and `requirements.lock` (`pip freeze` of the
  installed venv, all transitive pins). Each version was released at least 14 days before 2026-11-11 and
  supports Python 3.11. Newer releases of anthropic, coverage, pandas and pydantic were skipped because
  they were less than 14 days old.
- `config.yaml` with decisions D1–D14, and `src/mgtg/config.py`, a strict Pydantic loader (unknown keys
  rejected, every mutmut status must be mapped, undecided values are the string `TBD`).
- `.env.example`, `.gitignore`, `README.md`, package skeleton under `src/mgtg/`, `docs/SRS.md` and
  `docs/SDD.md` (skeletons; SDD has the M2 loop as a Mermaid diagram).

## M1 — what was done

- `data/humaneval/HumanEval.jsonl.gz` downloaded from
  https://github.com/openai/human-eval/raw/master/data/HumanEval.jsonl.gz on 2026-11-11 and committed
  (MIT license). SHA-256 `b796127e…979ef` is pinned in `config.yaml`, and `ensure_dataset` refuses a file
  that doesn't match.
- `src/mgtg/subjects/humaneval.py`: loader (Pydantic `Problem`), `check()` → pytest converter, workspace
  builder, verifier, CLI (`python -m mgtg.subjects.humaneval`).
  - Workspace dir name is `HumanEval_<N>` (the `/` in the task id would otherwise create nested dirs).
  - **split** mode: if `check()` contains only asserts (plus docstrings or `pass`), each assert becomes its own
    test function with `candidate = <entry_point>`.
  - **wrapped** mode: otherwise, the original `check()` is kept verbatim and called from one `test_check`.
  - Helpers defined in the prompt that the check uses (`poly`, `encode_cyclic`, `encode_shift`) are
    imported from `solution.py`.
- `src/mgtg/subjects/workspace.py`: shared `Workspace` description. `realworld.py`: interface plus TODO(M9).
- `src/mgtg/validate/sandbox.py` (minimal, pulled forward from M4 because verification has to execute
  tests): copies the workspace to a temp dir and runs pytest in its own process group with a hard timeout
  (the whole group is killed). The environment is rebuilt from scratch (no proxy vars or API keys,
  plugin autoload off). Results come per test from JUnit XML. `extra_env` passes `MUTANT_UNDER_TEST`
  through (D14). M4 adds the AST filter and `checks.py`.
- Package installed editable (`pip install --no-deps -e .`).
- Result of the real run is in `results/m1_workspaces.json`. Numbers are in that file, not repeated here.
- **Closed model:** `claude-haiku-5-5`. Prices in `config.yaml` come from
  https://platform.claude.com/docs/en/about-claude/pricing (retrieved 2026-11-11), row "Claude Haiku 5.5":
  base input and output per MTok for prompts up to 100,000 tokens, plus the higher tier for prompts over
  100,000 tokens. These are standard API prices: no Batch API discount, no prompt caching, and no 1.1x
  US-only inference multiplier.

## M2 — what was done

- `src/mgtg/mutation/runner.py`:
  - `run_mutmut(workspace, test_paths, timeout, status_mapping)` copies `solution.py` and the given tests
    into a **fresh temp dir** and writes a `[tool.mutmut]` pyproject. It runs `python -m mutmut run`
    there, in its own process group with a hard timeout and the sandbox's minimal environment.
  - It returns, for each mutant: name, mutmut status, mapped outcome (D7), diff, exit code and duration.
    It also returns the trampolined source.
  - Statuses and diffs come from mutmut's own `status_by_exit_code` and `get_diff_for_mutant`. They are
    read by `_mutmut_dump.py`, which runs as a subprocess inside the mutmut dir, because importing mutmut
    loads its config from the cwd.
- `run_tests_on_mutant(workspace, test_paths, mutated_source, mutant_name, timeout)` runs the given tests
  against one mutant through the sandbox. It uses mutmut's own mechanism: the trampolined `solution.py`
  plus `MUTANT_UNDER_TEST`, where `""` means the original. No diffs are applied by hand.
- `src/mgtg/mutation/score.py`:
  - `mutation_score(outcomes, equivalent)` computes MS = K/(M−E). The result is undefined (None) when
    M−E = 0.
  - It raises an error if a mutant in E was killed or is unknown.
  - `map_statuses` raises an error on any mutmut status that the config doesn't map.
- `src/mgtg/mutation/tool_info.py` writes `results/mutation_tool.json`: mutmut version, SHA-256 of
  `mutators.py`, the operator list and the operator-swap table. These are parsed with `ast` from the
  installed mutmut source.
- `src/mgtg/mutation/pilot.py` → `results/m2_pilot.json`: 5 HumanEval workspaces (HumanEval_0–4) with
  M0 tests. It records per-mutant results, runtime, a repeat run (are ids and diffs stable?), and a
  cross-check of the single-mutant mechanism against mutmut's statuses. All numbers are in that file.
- **mutmut 3.8.1 facts verified in M2** (D14 resolved):
  - Re-running `mutmut run` in the same dir after adding a killing test kept the stale `survived`
    result. A fresh dir gave `killed`. → Every evaluation runs in a fresh temp copy. The config flag
    `fresh_mutants_dir_per_evaluation` was removed because it is always on.
  - Test files must be listed in `also_copy`, or they are not copied into `mutants/`. `tests_dir` is
    deprecated, so test selection uses `pytest_add_cli_args_test_selection`.
  - `also_copy` cannot copy a single file inside a subdirectory, because it doesn't create the parent
    dir. The runner stages only the listed files and puts their top-level dir in `also_copy`.
  - Mutant ids and diffs are identical across fresh runs on the same source. This is needed to compare
    suites and to compute E.
- Runtime estimate (mutmut and test execution only; the inputs are the pilot's measured means in
  `results/m2_pilot.json`, the formula is in the M2 report): about 0.6 h (M2 stops after one round) to
  about 3 h (M2 uses all 15 budget-bounded rounds) of mutmut time. Plus at most about 1.3 h of
  single-test checks for 164 CUTs × 2 models × 3 seeds × {M1, M2}.
  - **LLM time is not included and is TBD.** It will be measured in the M3/M5 pilots and will probably
    dominate.
  - The 5 pilot CUTs are small, so larger HumanEval functions will take longer per mutmut run.

Commit hashes above are the ones after the 2026-11-11 history rewrite (author/committer email changed
to the GitHub noreply address with `git filter-repo --mailmap`; trees verified identical for all 7
commits, force-pushed with a lease). The old hashes were 389742f, 8abe732, 925ff18, d8f5a80, 2ae2e02,
59f0068, 9b869aa.

## M6 — experiment runner and metrics (2026-12-18)

**Code** (`src/mgtg/experiment/`):
- `selection.py` (D34): writes `results/experiment/selection.json` once (committed in e105857, before any run).
  It refuses to change an existing file that differs.
- `runner.py`: cells {method} × {model} × {seed} × {CUT}. Options: `--model open|closed`, `--seeds`,
  `--subjects S65|S20` (default: the set D34 assigns), `--tasks` (only CUTs of that set), `--methods`,
  `--run-name`, `--report-only`. Order: seed by seed, CUT by CUT, M0 → M1 → M2. M0 runs once per CUT, and M2's
  initial call replays M1's (D22). No duplicated logic: every M1/M2 cell goes through
  `pilot.run_tracked_gen_cell`, which is factored out of the pilot loop. It handles the generator, validation,
  cache, spend ledger, the attempt log with started/finished/aborted_spend_cap events, and moving partial
  suites aside on resume. M0 cells go through `pilot.run_m0_cell`. A lock prevents two runners on one output dir.
- Pre-flight, before any file is written:
  - open: Ollama reachable and the model listed in `/api/tags`; otherwise exit 5;
  - closed: `ANTHROPIC_API_KEY` present (never printed; otherwise exit 2), then the estimate, then exit 3
    without `--i-approve-paid-call`.
  - Paid runs use the hard cap `spending.experiment_max_cost_usd` (D33). When it is reached the run stops with
    exit 4, and the same command resumes it.
- A warning is printed when tracked files have uncommitted changes (the manifest records `git_dirty`).
- `metrics.py`, per cell, stored as `metrics` in the cell file and flattened into `cells.csv`:
  - final MS (raw) and all per-mutant statuses (E only in M7, D8);
  - line and branch coverage of `solution.py` (`coverage_tool.py`: pytest-cov inside the sandbox; `run_pytest`
    gained `extra_args`/`collect` for this);
  - flakiness: the final suite run `validation.flaky_reruns` = 3 times on the original. A test is flaky if its
    outcome changes; failed and error count as the same outcome. Tests that always fail are counted separately;
  - validity: first attempt and after repair;
  - calls: per phase, live vs cache replays;
  - tokens: total and live;
  - wall clock: live and cache-inclusive;
  - refusals and truncations, each per purpose;
  - USD, closed only: ledger cost of each live call, joined by `spend_id`;
  - calls, tokens and USD per killed mutant.
- `posthoc.py` (D30): a separate command, never run during generation.
  - Rebuilds the suite after every budget unit with `pilot_summary.suite_states`.
  - Runs mutmut on each distinct suite in a fresh temp dir.
  - Computes MS(1..B), carrying the last value forward after an early stop.
  - AUC = mean MS over 1..B; `auc_used` = mean over the calls actually used.
  - Checks that the rebuilt final suite gives the cell's final MS.
  - Writes `posthoc/<cell>.json` and `posthoc.csv`. Cells that already have a posthoc file are skipped unless
    `--force` is given.
- `manifest.json`, one entry per invocation:
  - git commit and dirty flag; config and selection SHA-256; versions of every pinned package;
  - open model: Ollama version and the model's digest/size/quantisation; closed model: Anthropic SDK version,
    API version, thinking, effort, prices and cap;
  - prompt SHA-256s, documented sampling defaults, caps, budget/generation settings, mutmut version;
  - hardware (platform, CPU count, memory) and a free-text `--note`.

**Tests:**
- `tests/test_experiment_runner.py` (19, fake LLM with the response cache, tiny CUT, real mutmut and coverage
  where cheap):
  - plan order and M0 once; subject-set resolution and refusal of CUTs outside the set;
  - pre-flight: unreachable, model missing, digest recorded;
  - flakiness, coverage parsing and a real coverage run, per-cell LLM metrics (refusals, truncations, cost,
    per killed mutant), ledger helpers;
  - end-to-end run → resume skips all → cells.csv; spend-cap stop;
  - a failed pre-flight writes no file; closed: no key → exit 2, no approval → estimate and exit 3, nothing
    written;
  - manifest (open and closed); the estimate with the D31 adjustment;
  - post-hoc: curve, carry-forward, AUC, mismatch detection, empty first suite, missing file, skip-when-done,
    real mutmut on copied files.
- `tests/test_experiment_selection.py` (4): includes a check that the committed selection equals a fresh build.
- Full suite: **378 pass**. Total branch coverage 96%. `runner.py` 96%, `metrics.py` 98%, `coverage_tool.py`
  100%, `posthoc.py` 97%, `selection.py` 97%.

**Smoke run** (`results/experiment/smoke_open/`; Ollama 0.40.16, qwen2.5-coder:7b digest `dae161e27b0e…`,
Q4_K_M). HumanEval/137 is the first CUT of S20 in drawing order; seed 1; M0/M1/M2. Ollama was started for the
run and stopped after it. All three cells finished, exit 0:

| Cell | MS | Line / branch coverage | Flaky | Calls (live / cached) | First-attempt / after-repair validity | Wall clock (cache-inclusive) |
|---|---|---|---|---|---|---|
| M0 | 21/23 | 1.0 / 1.0 | 0 | — | — | 1 s |
| M1 | 22/23 | 1.0 / 1.0 | 0 of 27 kept | 15 (15 / 0) | 25/35 → 27/35 | 270 s |
| M2 | 22/23 (end of targeting 21/23 after 7 calls; 8 fallback calls) | 1.0 / 1.0 | 0 of 34 kept | 15 (13 / 2) | 34/38 → 34/38 | 321 s (358 s) |

No refusals or truncations. Post-hoc on the smoke cells (24 s): AUC M1 0.881, M2 0.913. The rebuilt final suite
matched the cell's final MS in 2 of 2 cells, and the M2 curve reproduces the logged targeting-end MS (21/23 at
call 7). The smoke manifest has `git_dirty: true`, because the M6 code was not yet committed when it ran.
Because the response cache is shared, the main open run's HumanEval/137 seed-1 cells will replay these answers.

**Closed-model estimate** (printed by the runner without approval; nothing sent, no file written): 195 task ×
seed units. From the Haiku pilot: $0.0164 per unit → **$3.19**. D31-adjusted (each of the pilot's 6 cut kill
calls assumed to use the full 4096 cap, +18,432 output tokens): $0.0194 per unit → **$3.79**. Upper bound
$16.31. The adjusted estimate exceeded the first D33 cap of $3.50, so the cap was raised to **$4.00** (D33 update).
The adjusted estimate is now below the cap, and the ledger still stops the run cleanly if spending reaches it.

## D35-D36 — HumanEval_39 excluded; M7 re-evaluation (2026-12-22)

**What happened.** The main closed-model run (`results/experiment/closed_main`) was stopped twice by your swap
watchdog during the final mutmut run of HumanEval_39 M1 s3 (swap at 8.1 GB, then 13.3 GB with all other apps closed;
your figures, not from a results file). 345 of 455 cells are done; HumanEval_39 s3 (M1, M2) and 108 other cells remain.

**Decision D36.**
- **Exclusion.** HumanEval_39 is excluded from the closed-model main analysis for **all methods and seeds**
  (S65 -> S64). The reason is that its mutation analysis cannot complete within this machine's resources. A single
  hanging mutant grows to tens of GB within mutmut's per-mutant timeout (29 GB on 2026-12-18; your figure, not from
  a results file).
  - So lowering `max_children` does not bound the memory, and raising the timeout only lengthens the exposure.
  - The exclusion rests on infrastructure, not on any MS value.
  - Its existing cell files are kept, not deleted (M0, M1 s1/s2, M2 s1/s2), and the report lists them with the
    reason.
  - They also show memory-pressure artefacts, from the cell files: in M1 s2, mutant 25 is counted as killed
    (timeout) but survived in every other HumanEval_39 cell (M0, M1 s1, M2 s1/s2); mutant 35 is a segfault
    (a timeout in those cells).
- **Open model.** HumanEval_39 is not in S20 (checked in `results/experiment/selection.json`). The open-model run
  and the paired RQ3 analysis stay on S20; no replacement is drawn.
- **Runner options stay** (defaults unchanged, both recorded per invocation in `manifest.json` as `exclude_cuts`,
  `mutmut_max_children` and the effective `mutation.max_children`):
  - `--exclude-cuts <ids...>`: skip these CUTs of the subject set. Their cells are not planned, not created and not
    counted as done. An id outside the set is refused (exit 5).
  - `--mutmut-max-children N`: replaces `mutation.max_children` for this invocation only. It applies to every
    mutmut run of the invocation: M0, each M2 round, and each final score.
  - No `--mutmut-timeout` option is added.

**Decision D35 (M7).** In M7, the final suite of every cell is re-evaluated with mutmut on a quiet machine. If the
re-evaluated MS differs from the stored value, the mismatch is reported as a deviation, and the re-evaluated value
is used.

**Default options give the same cells as before (verified 2026-12-22).** The runner CLI ran twice with default
options, once on `HEAD` bb0a615 (git worktree) and once on the D36 code. Setup: fake LLM, 2 CUTs × seeds 1, 2 ×
M0/M1/M2, real mutmut, so 10 cells. The cell files were compared after removing timestamps, durations, run ids and
temp paths: they are identical. HEAD against itself also gives identical files, so the comparison is deterministic.
The manifests differ only in the three new keys. In code: without the options, `with_max_children` returns the same
config object, and `resolve_tasks` gives the same list as before.

**Why HumanEval_39 M1 s3 runs so long** (from saved files; mutmut 3.8.1 source):
- mutmut gives each mutant a CPU limit of `ceil((est + 1) × 15 × 2)` s and a wall timeout of half that, where
  `est` is the measured duration of the tests that cover the mutant. Every test covers `prime_fib`, so `est` is the
  duration of the whole suite.
- The s3 suite has two `prime_fib(12)` tests: 9.9 s and 8.8 s validation time, from calls ≥ 9. That gives
  est ≈ 18 s, so each mutant that hangs may run about 285 s.
- s1 has one such test (8.6 s): final mutmut run 180 s. s2 has two (8.7 + 8.7 s): 487 s, 8 timeouts and
  1 segfault. M0 and M2 s1/s2 have none: 19-22 s.
- Running for that long, each hanging mutant keeps allocating. With the default `max_children` (mutmut uses
  `os.cpu_count()` = 8), up to 8 of them run at the same time.
- Which mutants time out depends on the run conditions: M1 s1 timed out on 6, M1 s2 on 9 (other suites).

**Interrupted attempts of HumanEval_39 M1 s3** (checked 2026-12-22):
- Attempt `20261222T064607Z_..._d2a7ac14`: 15 live calls, all with `completed` ledger lines. Its partial suite was
  moved to `workspaces/humaneval/HumanEval_39/gen/_interrupted/` by attempt 2.
- Attempt `20261222T085501Z_..._aad46e59`: all 15 calls replayed from the cache (no spend). Its partial suite
  `gen/20261222T085501Z_..._aad46e59/m1_closed_s3` is still in place; the next attempt moves it aside
  (`unfinished_attempts` / `set_aside_partial`).
- Neither attempt has a `finished` line, and no cell file exists, so the next run re-runs the cell. Its 15 calls
  replay from the cache, with no paid request.
- The ledger has one open `pending` line, from 2026-12-18 (run `..._0be0da14`, worst case $0.0028). It is not from
  these attempts; it counts at its worst case, as designed.



| ID | Decision | Reason |
|---|---|---|
| D31 | Kill-call output cap **4096** for both models (`generation.output_caps.kill`). Repair stays 1024, suite 4096. | The pre-registered D25 rule fired on Haiku: 6 of 11 kill answers were cut at 1024 tokens, all non-degenerate (long `analysis` reasoning, cut before or inside `test_code`). See "M5 — closed-model (Haiku) pilot results". |
| D32 | Stop reason `refusal` is handled like truncation (D24): it counts toward B, is logged as `refused`, gets no format repair, and the generator moves on. Refusal counts are reported per purpose and model. | In the Haiku pilot, a refused kill answer got a format repair. That repair was refused at once (0 output tokens), so 2 budget units were lost for nothing. Ollama never refuses, so the rule is the same for both providers. |
| D33 | Spend cap for the main closed-model run: **$4.00** per output dir (`spending.experiment_max_cost_usd`; pilots keep `spending.max_cost_usd` = 1.00). First set to $3.50; **raised to $4.00 the same day** (D33 update). | $3.50: projection from the Haiku pilot, $2.77-$3.19 for 65 tasks × 3 seeds, before the D31 cap raise. Update to $4.00: the runner's estimate for S65 × 3 seeds is $3.19, or $3.79 D31-adjusted, which exceeded $3.50. The account balance is about $4.95 (your figure, not from a results file); the rest is reserved for M9. |
| D34 | **Pre-registered before any main run.** S65 = census CUTs with MS(M0) < 1 and >= 10 mutants, minus the dev set (HumanEval/64, /32, /96). Closed model (claude-haiku-5-5): S65 × seeds 1, 2, 3 × {M1, M2}. Open model (qwen2.5-coder:7b): S20 = 20 CUTs drawn from S65 with `random.Random(20261218).sample(S65, 20)` (S65 in natural task order) × seeds 1, 2, 3 × {M1, M2}. M0 for all of S65. RQ1 on S65 (closed) and S20 (open); RQ3 paired on S20. | Cost (closed) and local run time (open) allow the full subset only for the closed model. The selection is written once to `results/experiment/selection.json` by `python -m mgtg.experiment.selection` and committed before any run; it records the census SHA-256, and the command refuses to change an existing different file. |

Code changes for D31-D32 (2026-12-18): `config.yaml` (`output_caps.kill: 4096`, `spending.experiment_max_cost_usd`,
`experiment:` block), `config.py` (schema). `llm/base.py`: an unparsed answer with stop reason `refusal` returns
`LLMResult.refused`; no format repair is sent; `refused` is logged per call; `Usage.n_refused` is added.
`generators/common.py`: attempt status `refused`; cell `llm.refused_calls`. Tests: `test_llm.py` (2, replacing
the old refusal test, which expected a format repair) and `test_generators.py` (2: M1 suite call, M2 kill call,
repair call).

S20 (in drawing order): HumanEval/137, 10, 145, 111, 69, 154, 17, 139, 71, 94, 126, 95, 129, 38, 68, 87, 99, 89, 43, 108.

## M9-lite — replay demo (2026-12-26)

- `python -m mgtg.demo` (`src/mgtg/demo.py`) runs one cell again from the response cache and prints each step. The filter,
  the sandboxed tests, mutmut and coverage run live. A request that is not in the cache ends it with exit code 3.
- Default cells: open HumanEval_126 M2 seed 2 (the first targeted test misses, its repair kills the mutant) and closed
  HumanEval_134 M2 seed 1 (two targeted mutants, both killed).
- Checked with the network blocked by macOS (`sandbox-exec`) and no API key, on seven commands: the two defaults,
  HumanEval_43 (M2 seeds 1 and 3, M1 seed 1) and HumanEval_99 (M2 seed 3) give the recorded MS, calls and mutant
  outcomes; an unknown seed aborts. No file under `results/` or `workspaces/` changed.
- Not every cell was tried. A cell with a timed-out request, or whose error text differs between runs, would abort.
- Tests: `tests/test_demo.py` (12, all pass): cache only, abort on a miss, nothing written in the project, `.env` not read.
- The cache is git-ignored: the demo runs only where `results/cache/` exists.

## D40 — AST filter gap closed (2026-12-26)

- **Gap:** allowed modules expose other modules as attributes, so `typing.sys.modules['os']` passed the filter (found in
  M8, SDD section 6.4).
- **Fix:** `validation.blocked_attributes` now also holds the names under which an allowed module exposes a module outside
  the allowlist (`sys`, `_sys`, `enum`, `types`, `operator`, `contextlib`, ...), plus names such as `os`, `builtins`,
  `importlib`, `subprocess`, `socket`. The names are checked in `x.name`, `getattr(x, "name")`, `from m import name` and
  `case C(name=...)`. `getattr` and similar may only be called directly, not passed on as a value. Allowed modules stay
  reachable (`collections.abc`). The check is on names: a test using its own attribute called `types` is rejected too.
- **Tests:** the three expected-failure cases now pass as normal tests. New ones cover ten other routes, and one walks
  the real allowed modules and fails if any exposed module is missing from the list.
- **Effect on the results: none.** Of the tests the old filter accepted, the new one rejects 0 of 19744 files under
  `workspaces/**/gen/` and 0 of 19512 under `results/**/suites/` (copies of kept tests; the two sets overlap). Source:
  `results/self_quality/filter_d40_scan.json`.
- **Full test suite after the fix** (`results/self_quality/tests.txt`, `coverage.txt`, `coverage.xml`): 492 passed,
  0 failed, 0 xfailed. Coverage: line 97.7% (4469/4573), branch 91.7% (1121/1222), combined 96.5%. This replaces the
  figures of 2026-12-22 in "M8".
- All runs used the old filter. `config.yaml` changed, so its hash differs from the one in the run manifests.

## HumanEval_154 M1 s3 (open_main) — NOT_EVALUATED (2026-12-26)

- The final suite of `HumanEval_154__M1__open__s3` has no MS. mutmut reached the 900 s run limit
  (`timeouts_s.mutmut_run`) both in the run and in the D35 re-evaluation, after 6 of 15 mutants. It is the only such
  cell: 139 of 140 in open_main and 448 of 448 in closed_main are `ok`.
- **Likely cause:** every suite from call 10 on times out, and call 10 added `test_large_pattern_match_with_rotation`,
  which passes strings of 1,000,000 characters. It passes on the original in time but has to run for each mutant. Not
  confirmed by a run without this test.
- **Handling:** the rule fixed before the analysis (see "M7"): no stored value either, so seed 3 is left out of the CUT's
  M1 mean, which rests on seeds 1 and 2. No test was removed and no limit was changed. The cell has no AUC either.
- **Effect on E (D8):** E uses final suites only, so this cell does not count. After calls 5-9 its suite killed 12 of 15
  mutants, but E lists 4 mutants for HumanEval_154. At least one of them is therefore killable, and E is too large by at
  least 1 for this CUT. The published values follow D8 as defined and were not changed.

## M7 — analysis code (2026-12-26)

Run on the real data on 2026-12-26 (`results/analysis/`). The notes below were written before that run.


- `python -m mgtg.analysis.m7` reads only files below `results/` and writes `results/analysis/` (`m7_summary.md`,
  `m7_results.json`, two CSV files, three figures as PNG and PDF). It stops if a planned cell or its post-hoc file is missing.
  Tested on a synthetic results tree only (`tests/test_m7.py`).
- `bash scripts/night.sh` waits for the open_main post-hoc run, then runs self-mutation ("after" scores only, work dir
  `.selfmut_work/`, git-ignored), then M7. A failed self-mutation does not stop M7.
- `self_mutation.py report` now works without `--before`, because the baseline run was lost (see "M8").

Details that D8, D35 and D37 leave open, fixed here before any result was computed:
- E is one set per CUT over both models' final suites and M0. CUTs outside S20 rest on the closed model and M0 only.
- NOT_EVALUATED cells use the stored result; if that is missing too, the seed is left out of the CUT's mean. Both are counted.
- Differences of per-CUT means are rounded to 12 decimals before ranking, so float noise creates no false difference.
- If all differences are zero, p = 1 and r = 0; a bootstrap resample with only zeros also counts as r = 0.
- The AUC comparison (secondary, outside both families) is reported with an unadjusted p-value.

## M8 — own code quality and docs (2026-12-22, self-mutation 2026-12-26)

**Done**
- `docs/SRS.md`, `docs/SDD.md` and `README.md` are filled in.
- New tests: `tests/test_core_mutants.py` (AST filter, DTOs), `tests/test_budget_accounting.py` (budget and accounting),
  and three expected-failure cases in `tests/test_ast_filter.py` for a known filter gap (SDD section 6.4). No generated
  test or kept suite file in the saved runs uses the gap (`results/self_quality/filter_gap_scan.json`).
- Full suite run once on 2026-12-22 with `tests/self_quality/coverage_report.sh`: 450 tests collected, all five shards
  exited 0. The per-shard passed / xfailed counts were lost: the script named its logs so that pytest-cov erased them.
  The naming is fixed (checked on one test file); the next run writes the counts to `results/self_quality/tests.txt`.

**Coverage** (`results/self_quality/coverage_before.txt` → `coverage.txt`; "before" leaves out the tests added in M8).
The target of 80% is met. Line coverage is 97.6% and branch coverage 91.3% (`coverage.xml`); the "Cover" column combines both.

| Module | Statements | Missed | Branches | Partial branches | Cover |
|---|---|---|---|---|---|
| **All of `src/mgtg`** | 4006 | 97 → 95 | 1046 | 83 → 81 | 96% → 96% |
| `validate/ast_filter.py` | 96 | 2 → 2 | 56 | 2 → 2 | 97% → 97% |
| `mutation/score.py` | 31 | 0 → 0 | 8 | 0 → 0 | 100% → 100% |
| `llm/dto.py` | 40 | 0 → 0 | 14 | 0 → 0 | 100% → 100% |
| `generators/common.py` | 316 | 5 → 3 | 62 | 8 → 6 | 97% → 98% |

The lowest module is `src/mgtg/mutation/census.py` with 89%. `mutation/_mutmut_dump.py` is omitted (it runs only inside a subprocess).

**Self-mutation (2026-12-26)** — source: `results/self_quality/self_mutation.md` and `.json`

| Module | Scope | Mutants | Killed | MS |
|---|---|---|---|---|
| `validate/ast_filter.py` (after D40) | whole module | 251 | 243 | 96.8% |
| `mutation/score.py` | whole module | 44 | 44 | 100.0% |
| `llm/dto.py` | whole module | 72 | 66 | 91.7% |
| `generators/common.py` | 9 budget and accounting functions | 563 | 558 | 99.1% |
| **Total** | | 930 | 911 | 98.0% |

- `ast_filter.py` was run again after D40 (before the fix: 214 of 217 killed, 98.6%). The other three modules keep the
  results of the night run of 2026-12-26.
- 3 of the 8 survivors in `ast_filter.py` were there before D40. The 5 new ones change only the message or the line number
  of a violation, not whether a test is rejected.
- There is no "before" score: the baseline run was lost in the reboot of 2026-12-22, so the effect of the M8 tests on the
  score is not measured.
- `self_mutation.py report` now builds diffs only for mutants that were not killed. The old version built one for every
  mutant and discarded the rest, which took most of its time. The results of the three kept modules are unchanged.

## D39 — Ollama repeat-limit abort is a truncated call (2026-12-23)

- **What happened:** open_main seed 1 crashed in `HumanEval_139__M1__open__s1`, on the request after the initial suite
  call (call_seq 2, seed 1002), with `ollama HTTP 500: {"error":"prediction aborted, token repeat limit reached"}`.
  Ollama stops a degenerate repetition loop this way. The per-call seed is fixed (D22), so a resume would be expected
  to hit it again.
- **Decision:** HTTP 500 with "token repeat limit reached" in the body is handled like an answer cut at the output cap
  (D24): one call of B, `truncated: true`, `stop_reason: "repeat_limit"`, no format repair, no retry, the generator
  moves on. The raw error body is in `provider_meta.error_body`. Every other HTTP error stays fatal.
- **Authorised exception to the D38 freeze.** Files under `src/`: `llm/ollama_client.py` (the check) and `llm/base.py`
  (`repeat_limit` added to `TRUNCATED_STOP_REASONS`, which the D24 path and the metrics read). Prompts, sampling, seeds,
  caps, budget rules and the cache key are unchanged.
- **Token counts:** Ollama reports none for an aborted request. They are logged as null, the cell gets
  `tokens_unknown: true`, and its token totals are a lower bound.
- **Cache:** it already stored every HTTP 200 answer, including truncated and refused ones, but no timeouts or HTTP
  errors. The abort is now cached like a truncated answer, so a rerun of the cell replays the same outcome.
- **Earlier runs:** no line in the open-model `llm_calls.jsonl` files (674 calls, 197 of them in open_main) and no file
  in the response cache contains this error. The logs alone cannot prove this, because before D39 a failed request
  raised before it was logged. Finished cells are unaffected because the error ended the process, so no cell could
  finish after it.
- **Two code versions in seed 1:** the cells finished before the crash ran on bca29de, the rest will run on the D39
  commit (`manifest.json` records the commit per invocation). The two versions differ only when this error occurs.
- `analysis/pilot_summary.py`, `pilot_analysis.py` and `output_tokens.py` have their own lists of truncation stop reasons
  without `repeat_limit`. Not changed (freeze); extend them if they are ever used on open_main.

## D38 — scope cut for the deadline (2026-12-22)

The deadline is Saturday 2026-12-26.

- **Dropped, reported as future work:** the real-world modules of M9 (RQ4) and the Pynguin baseline (M3, optional in
  the midterm report). D10 is therefore not used. `subjects/realworld.py` stays an interface without implementation.
- **Demo:** the live demo replays a recorded run step by step and needs no model and no network. It is built in M9-lite
  on Thursday 2026-12-24.
- **Freeze:** until the open-model runs (open_main, seeds 1-3, the nights after this decision) are finished, nothing
  under `src/` and nothing in `config.yaml` changes, and Ollama is not used for anything else. This keeps the three
  seeds on one code version and avoids load on the machine.
- **Consequence for the paper:** the conclusions hold for HumanEval functions only. This is a threat to external
  validity.

## D37 — statistics, pre-registered (2026-12-22)

Fixed after closed_main finished, before any of its results were analysed, and before the open main run.

- **Tests (RQ1, RQ3).** Two-sided paired Wilcoxon signed-rank test on per-CUT means over seeds 1-3,
  `zero_method="pratt"`, alpha 0.05.
- **Effect size.** Matched-pairs rank-biserial correlation with a bootstrap 95% CI (fixed seed).
- **Multiple comparisons.** Holm within each family. Comparisons with M0 are descriptive only (no test).

| Family | Comparisons |
|---|---|
| RQ1 (4) | M2 vs M1, closed, S64, final MS; M2 vs M1, open, S20, final MS; the same two on MS without E |
| RQ3 (2) | closed vs open, M2, S20; closed vs open, M1, S20 (final MS) |

- **Metrics.** Primary: final MS (D30). Secondary: AUC of MS-vs-calls (D30), outside both families. E per D8, computed
  after the D35 re-evaluation, so from the re-evaluated statuses.

Implementation details, fixed here so that they are not chosen after seeing results (proposed by the coding agent,
accepted by the user on 2026-12-22 before the post-hoc run):
- Bootstrap: CUTs (pairs) resampled with replacement, 10,000 resamples, percentile interval, seed 20261222.
- Rank-biserial r = (W+ - W-) / (W+ + W-) on the same Pratt ranks as the test (zero differences are ranked, then their
  ranks are dropped). Positive r means M2 > M1 (RQ1) or closed > open (RQ3).
- A CUT whose MS is undefined (M - E = 0) is left out of that comparison, and the number left out is reported.

**What had been seen before this was fixed.** The completeness check of closed_main printed cell counts, stop
reasons, calls used, mutmut timeout counts and spend, but no MS value. The stop reasons do say something about
outcomes: 64 of the 192 M2 cells of S64 stopped with `no_survivors`, so they killed every mutant. No M1 vs M2
comparison was computed. The runner's console log prints each cell's MS while it runs. The per-cell HumanEval_39
figures in "D35-D36" were also known.

## Post-hoc command extended for D35 (2026-12-22)

`python -m mgtg.experiment.posthoc` now covers D30 and D35 in one run (not yet run on closed_main):
- M0 cells are included (final suite only; before, only M1/M2 cells were evaluated).
- Every cell gets a `check`: `ok`, `MISMATCH` or `NOT_EVALUATED` (mutmut gave no MS). It is printed per cell, and all
  cells that are not `ok` are listed at the end. Mutants whose killed/survived outcome changed are listed too, also when
  the MS is equal.
- The re-evaluated per-mutant statuses are saved (`final_reeval`); E (D8) is computed from them.
- New options `--exclude-cuts` (needed for HumanEval_39, D36) and `--mutmut-max-children`. Files are written atomically,
  a lock refuses a second run, and the same command resumes after a stop.
- **Bug fixed before any post-hoc run on closed_main:** `pilot_summary.suite_states` read `call_seq` as the budget
  unit. A format repair costs one unit but shares its call's `call_seq`, so after a format repair the rebuilt suites
  got later tests too early. This would have changed the MS-vs-calls curve and the AUC, not the final MS. It affects 45
  of the 384 S64 M1/M2 cells. `budget_units` now maps `call_seq` to units. Check against the suite sizes the run logged
  (final, each M2 round, end of targeting): 59 of 1083 differed before the fix, 0 after.

## M5 — closed-model (Haiku) pilot results (2026-12-18)

Run: `results/m5_pilot_haiku_s1` (claude-haiku-5-5, the 3 dev tasks, run seed 1, B = 15, v4 prompts, D29 caps, one
invocation, run id `20261218T084222Z_m5_pilot_4fc7d84d`). Analysis from saved files only, no model calls:
- `python -m mgtg.analysis.pilot_analysis --out results/m5_pilot_haiku_s1 --compare-with results/m5_pilot_v4_s1`
  → `analysis.md` (section 8 = Haiku vs Qwen seed 1, same tasks).
- `python -m mgtg.analysis.closed_pilot --out results/m5_pilot_haiku_s1 --compare results/m5_pilot_v4_s1
  results/m5_pilot_v4_s2 results/m5_pilot_v4_s3 results/m5_pilot_small results/m5_pilot_small_v3 --mutant
  HumanEval_64 solution.x_vowels_count__mutmut_2` → `closed_pilot.md/.json` (new module: kill rate across pilots,
  paid cost per cell from `spend.jsonl` joined to the call logs by `spend_id`, cost projection).
- `table.md`/`summary.json` regenerated with `pilot --provider closed --report-only` (no calls) after the label fix.

**Spend.** 73 paid requests, all completed, 255,913 input / 46,993 output tokens, **$0.0491** of the $1.00 cap.
Every ledger entry matches a live call of a cell (0 unmatched). 4 calls were free cache replays (M2's initial call(s)
= M1's).

**Final MS (M0 / M1 / M2; M2 at end of targeting → end of budget).**

| Task | M0 | M1 Haiku | M2 Haiku, end of targeting | M2 Haiku, end of budget | M2 calls | M1/M2 Qwen s1, s2, s3 |
|---|---|---|---|---|---|---|
| HumanEval/64 | 20/21 | 20/21 | 21/21 | 21/21 | 2 (no survivors) | all 20/21 |
| HumanEval/32 | 41/48 | 43/48 | 40/48 (13 calls) | 43/48 | 15 | M1 36, 39, 38; M2 36, 36, 38 (/48) |
| HumanEval/96 | 19/20 | 19/20 | 19/20 | 19/20 | 15 (12 fallback) | all 19/20 |

On HumanEval/32, M2's 2 fallback calls (D27) raised MS from 40/48 to 43/48, the same as M1. Haiku beats Qwen on /32 in
both methods.

**M2 kill rate** (targets whose kill test failed on the target at validation / targeted; in brackets: targets
killed in M2's final run by any test):

| Pilot | Model | Accepted / targeted | Killed in final run |
|---|---|---|---|
| m5_pilot_haiku_s1 | Haiku | 2/11 (18%) | 5/11 |
| m5_pilot_v4_s1 | Qwen | 0/8 | 0/8 |
| m5_pilot_v4_s2 | Qwen | 1/10 | 1/10 |
| m5_pilot_v4_s3 | Qwen | 0/8 | 1/8 |

Haiku's 9 targets on /32 ended as: 1 accepted (find_zero#19), 1 missed target (#23), **6 truncated at the kill
cap** and **1 refused** (#21, see below). The truncation, not the test idea, is where most
kill calls were lost.

**HumanEval/64, vowels_count#2** (`vowels = "aeiouAEIOU"` → `"XXaeiouAEIOUXX"`). M2 kill call 2 (301 output tokens,
first attempt, accepted):
```python
from solution import vowels_count

def test_uppercase_x_not_counted_as_vowel():
    assert vowels_count("XaX") == 1
```
On the mutant, `X` is in the vowel string, so "XaX" gives 3 instead of 1. Haiku's analysis says the mutant also
counts lowercase `x`, which is wrong, but the test uses uppercase `X` and works. The mutant is killed in M2's final
run. It survived M0 and M1 here and M0, M1 and M2 in every Qwen pilot (v4 s1-s3, small, small_v3; M2 targeted it in
all five). So it is not "possibly equivalent". Under D8 it would only have counted as equivalent if no final suite of
any method killed it.

**Validity (RQ2 view), Haiku vs Qwen seed 1, first attempt → after repair** (`analysis.md` section 8):

| Method · purpose | Haiku | Qwen s1 |
|---|---|---|
| M1 initial | 14/15 → 14/15 | 10/15 → 10/15 |
| M1 more | 121/135 (90%) → 129/135 (96%) | 23/56 (41%) → 25/56 (45%) |
| M2 kill (valid) | 4/11 → 4/11 | 2/8 → 6/8 |
| M2 kill (kills target) | 2/11 → 2/11 | 0/8 → 0/8 |
| M2 more | 62/65 (95%) → 63/65 (97%) | 28/46 (61%) → 28/46 (61%) |

Haiku's M1 produced 135 "more" tests against Qwen's 56 in the same 15 calls: more parsed answers, fewer repairs needed.
The main remaining failure is OverflowError on /32 (6 of 7 not fixed by the repair).

**D25 rule check (D29 caps).** Truncated calls: suite purposes (cap 4096) 0 of 46, repair (1024) 0 of 19,
**kill (1024) 6 of 11**, all on HumanEval/32 (targets find_zero#15, #29, #3, #18, #14, #4). All 6 are
**non-degenerate**: Haiku writes a long step-by-step `analysis` (raw answers of 2,020-2,404 chars) checking
candidate polynomials by hand, and the cap cuts it before `test_code` (5 of 6) or inside it (1). There are no repetition loops (the
growing-asserts pattern was 0 of 6). **The pre-registered D25 rule fires for the kill purpose.** I have not
changed any cap: that needs your decision (proposed D31: raise the kill cap for both models, e.g. to 2048, like
D29). Alternatives: keep the cap and report it as a closed-model cost of the shared schema; or shorten `analysis`
in the prompt (but prompts are frozen at v4). Note that a higher cap also raises the worst case per kill call in the
spend ledger.

**Refusal (new failure mode).** HumanEval/32 M2 call 12 (kill find_zero#21): stop reason `refusal`
(`refusal: reasoning_extraction`) after 802 output tokens of analysis. Because the answer did not parse, the
generator sent a format repair, which was refused at once (0 output tokens). That cost 2 budget units and gave no
test. D24 covers only truncation. Open question: should a refusal also get no format repair (count toward B, log as
`refused`, move on)? Same for both providers, since Ollama never refuses.

**Cost per task × seed (M1 + M2, paid calls only).** /32 $0.0168, /64 $0.0101 (M2 stopped after 2 calls),
/96 $0.0222; mean **$0.0164** (M1 $0.0085-0.0120 per cell, M2 $0.0004-0.0102). Projection (`closed_pilot.md`):

| Target | Tasks × seeds | Unadjusted (mean × cells) | Mutant-scaled (cost per census mutant × mean mutants) |
|---|---|---|---|
| 68-candidate subset minus dev set | 65 × 3 | $3.19 | $2.77 (mean 25.74 mutants vs 29.67 in the dev set) |
| all HumanEval | 164 × 3 | $8.05 | $4.53 (mean 16.68 mutants) |

Caveat: in this pilot, mutant count does not predict cost. /96 has the fewest mutants (20) and costs the most,
because B fixes the call count (M1 always 15; M2 15 unless no survivors) and cost follows prompt and answer length.
The scaled figure is a rough lower variant, not a fit. If the kill cap is raised (D31), kill calls that would have been cut get more
expensive. Either way,
`spending.max_cost_usd` ($1.00 per output dir) must be raised for a main closed-model run.

**Fixes in this step.**
- `pilot_analysis.py` section 5 ("calls that hit the output cap") and the latency "excluding cap hits" row
  checked only Ollama's `length`. Anthropic's `max_tokens` was missed: section 5 showed 0 while 5b showed 6. Both
  now use `TRUNCATED_STOPS`. Test: `test_build_counts_anthropic_max_tokens_as_cap_hit`.
- `pilot.py` projection label: the closed-model cost line said "open-model token counts used as a proxy" even for
  Haiku cells. It now depends on the cells' provider: `measured` (all cells from the closed provider; label
  "cost", names the model, notes cache replays are included), `proxy` (open cells; unchanged text) or `mixed`.
  `summary.json` keys are now `closed_model.usd`, `token_source`, `usd_note` (were `usd_proxy`, `usd_proxy_note`;
  older pilots' summary.json files keep the old keys). Test: `test_projection_label_names_where_closed_model_tokens_come_from`.
- Tests: `tests/test_closed_pilot.py` (6). Full suite **352 pass**; total branch coverage 96%, `closed_pilot.py` 97%,
  `pilot_analysis.py` 95%, `pilot.py` 95%.

## M5 — D29, D30 and the paid-run guard (2026-12-16)

| ID | Decision | Reason |
|---|---|---|
| D29 | Output caps: suite (m1 suite + m1 more) **4096**, repair **1024**, kill stays **1024**; same for both models (`generation.output_caps`). | The pre-registered D25 rule fired in the v4 pilot: 4 non-degenerate answers cut in seed 1 (HumanEval/96, hardcoded lists of 168 primes); the longest uncut more_suite answers used 2001 and 2014 of 2048 tokens. Details in "M5 — v4 pilot results". |
| D30 | **Pre-registered before any main run.** RQ1 primary metric = final MS per CUT (as in the midterm report). Secondary = area under the MS-vs-calls curve. It is computed **after** the run, from per-call suites rebuilt from the saved test records (kept files + the call_seq of each test's last request) and evaluated with mutmut in a fresh dir. Generation is not affected. | The feasibility check on the v4 pilot reconstructed the logged suite sizes in 50 of 50 checks. Extra mutmut cost at census timings is about 1.4 h (M1) + 1.1 h (M2) for 164 CUTs × 3 seeds, at most 4 h per part; generated suites can be up to 44× slower than M0. On 2 of 3 dev tasks M2's targeting ends after 3-6 calls, so final MS alone cannot show whether M2 gets there with fewer calls. |

**Paid-run guard (implemented, tested with a fake SDK; no paid call made).**
- `config.yaml` `spending.max_cost_usd: 1.00`: a hard cap per output dir, counting all invocations together, so a
  resumed run keeps counting.
- `mgtg.llm.spend.SpendLedger` writes `<out>/spend.jsonl`:
  - **Before** every paid request it computes the request's worst-case cost. The input bound is prompt + schema
    UTF-8 bytes (byte-level BPE: tokens ≤ bytes) + 2000 tokens of overhead; the output bound is the request's cap.
  - If spend + worst case would exceed the cap, it writes `refused`, raises `SpendCapReached`, and sends nothing.
  - Otherwise it writes `pending` (flushed + fsync), and after the answer `completed` (reported tokens and cost)
    or `failed`.
  - Spend = actual cost of completed requests + worst case of every request without a `completed` line. That
    covers requests interrupted mid-flight and failed requests, where it is unknown whether they were billed.
  - Cache replays are not sent and cost nothing.
- `AnthropicClient` takes an optional `spend_ledger`. The ledger id and cost go into `provider_meta`. Cached log
  lines repeat the original values, so the cost report reads the ledger, not the logs.
- `pilot --provider closed` (cell labels `m1_closed_s<seed>`) runs in this order:
  1. Pre-flight: `ANTHROPIC_API_KEY` set in the environment or `.env`. If not, it prints one line and exits 2;
     the value is never printed.
  2. Prints the estimate: calls, input/output tokens and USD. The upper bound has every call sent at the largest
     cap, with input = the largest observed prompt in bytes + allowance. The realistic figure comes from the live
     calls of the v4 Qwen pilot, mean over seeds.
  3. Without `--i-approve-paid-call`: exit 3, nothing sent, no output dir created.
  4. When the cap refuses a request: the run stops with exit 4. Finished cells stay, `attempts.jsonl` gets
     `aborted_spend_cap`, and the same command (after raising the cap) resumes the unfinished cell. The
     report/`summary.json` gain a spend section.
- Estimate for the dev-set pilot (3 tasks × M1 + M2, B = 15, prices from config): upper bound 90 calls,
  1,033,680 input / 368,640 output tokens, **$0.2877**; realistic (Qwen proxy) 83 calls, 124,846 / 20,858 tokens,
  **$0.0229**; cap $1.00. Printed by the command itself; not stored in `results/`.
- Tests: `tests/test_spend.py` (22): prices and long-context tier, ledger states, interrupted/failed/refused
  requests, crash-cut ledger line, client order (pending before send, completed after), refusal sends nothing,
  format repairs charged, cache hits free, the three SDK error types, and the pilot paths (no key → one line;
  no approval → estimate only; cap reached mid-cell → exit 4, M0 kept, resume after raising the cap, spend equals
  the sum of the fake responses).
- Two existing D25 tests now read the caps from `config.yaml` instead of the old literals (2048/512). The literal D29
  values are checked once in `test_spend.py`. Full suite: **343 pass** (321 before); total branch coverage 96%,
  `spend.py` 99%, `pilot.py` 95%.

(Done 2026-12-18: closed-model pilot run into `results/m5_pilot_haiku_s1`; see "M5 — closed-model (Haiku) pilot results".)

## M5 — v4 pilot results (2026-12-16)

Runs: `results/m5_pilot_v4_s1`, `_s2`, `_s3` (same 3 tasks, run seeds 1, 2, 3, qwen2.5-coder:7b, v4 prompts, D24-D28,
commit f5406c9; seed 1 in two invocations 7 s apart; every seed-1 cell comes from the second). Analysis from saved
files only (no model calls, no test runs, no mutmut runs):
- per seed: `results/m5_pilot_v4_s<n>/analysis.md` (`python -m mgtg.analysis.pilot_analysis --out ...`); diff checks
  14/14, 16/16, 14/14; 0 accepted-vs-final mismatches.
- across seeds: `results/m5_pilot_v4_summary.md`, by the new `python -m mgtg.analysis.pilot_summary --pilots
  results/m5_pilot_v4_s1 results/m5_pilot_v4_s2 results/m5_pilot_v4_s3 --compare-v3 results/m5_pilot_small_v3
  --out results/m5_pilot_v4_summary.md` (MS mean ± std, kill attempts, calls per phase, wall time median/IQR,
  cut-off calls, suite reconstruction). A hand-written review is at the end of that file. Tests: 321 pass
  (8 new for `pilot_summary`, which has 93% branch coverage; total 96%).

**Facts measured** (3 tasks × 3 seeds; too few for statistics, values from the summary):
- MS mean ± sample std over seeds. HumanEval/64: M0, M1 and M2 are all 20/21 in every seed. HumanEval/96: M0, M1
  and M2 are all 19/20 in every seed. HumanEval/32: M0 0.854; M1 0.785 ± 0.032 (36, 39, 38 of 48); M2 0.764 ± 0.024
  (36, 36, 38 of 48), the same at the end of targeting and at the end of the budget. v3's HumanEval/64 M2 16/21 did not
  recur in any v4 seed.
- **M2 killed 1 of 26 targets** (seed 1: 0/8, seed 2: 1/10, seed 3: 0/8). 15 were missed (kept, D3), 10 rejected.
  v3, seed 1: 0/12. **v4 shows no measurable effect of D26.** HumanEval/64 (M2 20/21 in every v4 seed, against
  16/21 in v3) did not improve because of kill tests in general. Per seed, from the round measurements in the
  M2 cells: seed 1 was already 20/21 after the initial suite; in seed 3 a test that *missed* its target (#2)
  killed 4 other survivors (5 → 1). Only in seed 2 did the one accepted kill test (target #13) kill 4 survivors,
  #13 included (5 → 1). M1 reaches the same 20/21 in all three seeds.
- Calls per phase, M2. HumanEval/64 and /96: targeting ends after 3-6 calls (`all_survivors_targeted`; only 1-2
  survivors), and 9-12 fallback calls follow (D27). HumanEval/32: targeting uses all of B, with no fallback. Over
  the 9 M2 cells: initial 22, targeting 48, fallback 65 calls. So on 2 of 3 tasks, M2 spends most of B like M1.
- Wall time per cell, median (IQR) over 9 cells: M1 474 s (418-510), M2 392 s (317-448) wall or 466 s (369-515)
  without the cache, M0 1 s (1-18). Highest: HumanEval/96 M2 seed 1, 1695 s wall.
- Cut-off calls: 4, all in seed 1 on HumanEval/96: M1 more_suite, M2 fallback more_suite, and 2 M2 repair_more.
  Seeds 2 and 3 have none. Placeholders: 0 of 598 parsed tests.
- Reconstruction of the suite after every call: 50 of 50 checks against the counts the run logged pass (see item 3).

**D25 check (cut-off answers).** None of the 4 is degenerate. All are long because tests hardcode the 168 primes below
1000, at about 1.5 characters per token, about 530-670 tokens per list. M1 call 13 is complete except the closing
`]}`. M2 call 9 has 4 complete tests. The two repairs carry a single 168-element list, which does not fit in 512
tokens. Two of the lists in M1 call 13 are wrong (`count_up_to(10000)` and `count_up_to(2000)` are given the primes
below 1000). The rule ("a non-degenerate answer cut off → raise the cap for that purpose") **fires for more_suite
and repair**. The longest more_suite answers that were not cut off also used 2001 and 2014 of 2048 tokens. Other
purposes: max 495 (suite, cap 2048), 213 (kill, cap 1024), 169 (repair, cap 512).
**D29 (approved 2026-12-16, applied):** suite cap (m1 suite and m1 more) 2048 → 4096, repair 512 → 1024, kill
stays 1024, same for both models (`generation.output_caps`). Reason: the pre-registered D25 rule fired (4
non-degenerate answers cut in seed 1; longest uncut answers 2001/2014 of 2048). The proposal text below is kept
as it was written.
Proposal as written: Cost: only answers that would have been cut get longer
(open model: 0.11-0.17 s per output token in the 4 cut-off calls). On Haiku, output tokens are billed only when
generated. Alternative: keep the caps and report the 4 cut-offs as a D24 loss (2 of 27 pilot cells affected).

**Feasibility: MS after every call, reconstructed after the run (no implementation yet).** Feasible without
changing generation. A kept test enters the suite at the last request that worked on it: its `call_seq`, or the
`call_seq` of its repair from `llm_calls.jsonl` `context.test_seq`. The generator writes the kept file only then, and
`suites/<ws>/<cell>/` holds the exact files. The rebuilt sizes match all 50 logged counts (final kept files, every
M2 round's `n_tests`, `targeting_end`). Post-hoc evaluation: copy the workspace, add the subset, run mutmut in a
fresh `mutants/` dir (D14). Nothing goes back to the generator.
Extra mutmut runs per cell (distinct suites other than the final one): M1 2-11 (mean 5.3); M2 fallback 0-5 (2.6);
M2 within rounds (the rounds are measured already) 0-5 (1.3). Projection to 164 CUTs × 3 seeds at census
timings (323 s per full pass): M1 about 1.4 h, M2 fallback 0.7 h, M2 within rounds 0.4 h; at most 4.0 h each (15
runs per cell). Census time is only a lower bound. Generated suites ran mutmut 1.0-44× slower than M0 (median
1.55×); the worst case is seed 2 HumanEval/96 M1, 38 s per run against 0.9 s. Caveats: subset runs can turn
`killed` into `timeout` (both killed under D7), and subsets assume the test files are independent.

**Prompts are frozen at v4** (`m1_suite_v4`, `m1_more_v4`, `m2_kill_mutant_v4`, `repair_v4`). **Development set =
HumanEval/64, /32, /96**: excluded from the Qwen subset selection in M6; closed-model results reported with and
without them.

**Open decisions (not acted on):**
1. (closed 2026-12-16) D29 caps approved: suite 4096, repair 1024, kill 1024.
2. (decided 2026-12-16 as D30) Per-call MS reconstruction: implement as a post-run analysis step (M7)? Needed for "MS vs calls" curves and for an
   M1-vs-M2 comparison at equal calls when M2's targeting ends early.
3. M2's kill rate stays near 0 with the open model (1/26). This is a result for RQ1/RQ3, not a reason to change the
   frozen prompts.

## M5 — decisions D26-D28 (2026-12-12)

Decided after the v3 pilot (evidence: `results/m5_pilot_small_v3/analysis.md`, section 9). Prompts are now **v4**
(`m1_suite_v4`, `m1_more_v4`, `m2_kill_mutant_v4`, `repair_v4`; v3 is in git history). No model calls were made.

| ID | Decision | Pilot evidence (v3, seed 1, qwen2.5-coder:7b) |
|---|---|---|
| D26 | **Concrete missed-target feedback (M2 only).** a) `m2_kill_mutant_v4` adds one rule: "The mutant survives every current test, so no input that appears in the current tests can distinguish it. Use a new input that reaches the changed line and makes the result differ." b) The repair after a missed target names the calls to the entry point in the missed test, read with `ast` (source order, no duplicates, max 5, an argument over 40 characters shortened to 37 + `...`; `generators/common.py` `entry_point_calls`): "Your test passed on the mutant too: `<calls>` give the same result on the original and the mutant. Choose a different input that reaches the changed line and makes its outcome differ." ("gives" for one call.) No extra execution. If no call can be extracted (unparseable code, the function called through an alias), the previous generic text is sent. The repair after `missed_target` stays (r = 1). The sent text is logged per attempt (`Attempt.feedback`). | §9.2: the missed-target feedback was a fixed text with no input or values. §9.3: 5 of 5 HumanEval/64 kill answers used `'ACEDY'`, an input already in the current tests, which ends in uppercase `Y` and so masks the mutated `s[-1] == 'y'` disjunct; 4 of 5 repairs still asserted `'ACEDY' == 3`. M2 killed 0 of 12 targets. |
| D27 | **Equal budget use.** When M2 has survivors but every one has been targeted (D18) and calls are left, it spends the rest of B on M1-style "more" calls (`m1_baseline.more_tests`: same template, same validation, no mutant information). Every call (`llm_calls.jsonl` `context.phase`) and every test record (`phase`) logs its phase: `initial` / `targeting` / `fallback_more` (M1: `initial` / `more`); cells report `calls_per_phase` and `fallback_calls`. `targeting_end` records the MS measured when targeting ended (from that round's mutmut run; if targeting ran until B, from the final run), so the report shows "MS at end of targeting" and "MS at end of budget" (pilot table: new columns). Stop reasons stay logged (`all_survivors_targeted` etc. describe how targeting ended). **Interpretation, to confirm:** with no survivors at all (`no_survivors`), M2 stops without a fallback, since MS is already 1 on the measured mutants and further calls would only add cost. | §9.2 / "Facts measured": M2 used 12 and 4 of 15 calls on HumanEval/64 and /96 (stop `all_survivors_targeted`), M1 always 15 (D19). Unequal budget use mixes "mutation feedback" with "fewer calls" in RQ1 and in cost per killed mutant. |
| D28 | **Float tolerance rule in all four task templates** (same line in `m1_suite_v4`, `m1_more_v4`, `m2_kill_mutant_v4`, `repair_v4`): "If the function returns a float, compare with a tolerance (abs(result - expected) < 1e-6), never with ==." | §9.4: on HumanEval/32, 6 of 6 first kill answers compared the float root exactly or one-sidedly with 1.0 and failed on the original (0.9999999999417923). Added to M1's templates too, so M1 and M2 get the same rules. |

**Development set.** HumanEval/64, /32, /96 (the 3 pilot tasks) are the development set: the prompts were tuned
on them. They are excluded from the Qwen subset selection (to implement in M6; the pilot command still selects
them with `--n-tasks 3 --select-seed 1`), and closed-model results will be reported with and without them.
**Prompts are frozen after the v4 pilot.**

Closed open decisions from the v3 pilot: 1 (feedback) → D26; 2 (repair after missed target) → kept, r = 1;
3 (more seeds) → the v4 pilot runs seeds 1, 2, 3. Tests: 313 pass (296 before; new tests for D26 call
extraction, fallback, message, template rule; D27 fallback start, full budget, phase logging, targeting-end
MS, no fallback when B runs out or nothing survives; D28 line in all four templates; pilot table columns).

**Next step (not started):** v4 pilot, same 3 tasks, seeds 1, 2, 3, each into its own `--out`:
```
.venv/bin/python -m mgtg.generators.pilot --n-tasks 3 --select-seed 1 --seed 1 --out results/m5_pilot_v4_s1
.venv/bin/python -m mgtg.generators.pilot --n-tasks 3 --select-seed 1 --seed 2 --out results/m5_pilot_v4_s2
.venv/bin/python -m mgtg.generators.pilot --n-tasks 3 --select-seed 1 --seed 3 --out results/m5_pilot_v4_s3
```

## M5 — v3 pilot results (2026-12-12)

Run: `results/m5_pilot_small_v3/` (same 3 tasks, run seed 1, qwen2.5-coder:7b; v3 prompts (D23), D24, D25 caps;
one invocation at commit e132c4a). Analysis from saved files only (no model calls, no test runs):
`results/m5_pilot_small_v3/analysis.md`, by
`python -m mgtg.analysis.pilot_analysis --out results/m5_pilot_small_v3 --compare-with results/m5_pilot_small`,
and `output_tokens.md` by `python -m mgtg.analysis.output_tokens --out results/m5_pilot_small_v3`. Diff check 18/18.

**Facts measured** (3 tasks, one seed, so no statistics):
- MS (M0 / M1 / M2): HumanEval/64 20/21 / 20/21 / **16/21**; HumanEval/32 41/48 / 38/48 / 36/48; HumanEval/96 19/20 for
  all three. Calls M1 / M2: 15/15, 15/12 (64), 15/15 (32), 15/4 (96).
- **M2 killed 0 of 12 targets** (v2: 1 of 11): 10 tests kept as `accepted_missed_target`, 2 rejected. M2's MS did not
  move from its initial suite on any task.
- v2 → v3 validity (section 8): M1 `more` tests valid on first attempt 3/40 (8%) → 46/75 (61%), final 10/40 → 51/75
  (68%): the D23 import line fixed the NameErrors. M2 kill tests valid on first attempt 0/11 → 6/12, final 5/11 →
  10/12, but kill their target 1/11 → 0/12.
- Truncation: 0 calls cut off in v3 (v2: 6). Largest answers: kill 257 tokens (cap 1024), repair 106 (cap 512),
  m1 more 1397 (cap 2048). D25 re-check for the open model: no change needed. Placeholders: 0 of 160 tests.
- **A missed target gets a repair call** (`common.py` `process_test`: only status `accepted` stops before r; the
  feedback is the fixed text "the test passed on the mutant, so it does not distinguish the mutant from the
  original", `checks.py:149`). If the repair does not kill, the first version that passed on the original is kept
  (D3). The feedback carries no input or observed values.
- HumanEval/64: all 4 mutants M1 kills and M2 misses (#9, #10, #12, #13) change the `s[-1] == 'y'` disjunct. All 5 M2
  kill answers used `'ACEDY'` (docstring example, already in the suite), which ends in uppercase `Y`, so the other
  disjunct masks the change. M1 kills them with inputs ending in lowercase `y` (e.g. `'bcdy'`; derived by reading
  the code, not executed). v2's M2 had killed them with `'ACEDy'`.
- HumanEval/32: all 6 first kill answers compare the float root with 1.0 (`==`, `>=`, `>`) and fail on the original
  (0.9999999999417923); repairs either repeat that (2 rejected) or weaken the assertion until it passes on both
  versions (4 kept, missed).
- Report tooling: `pilot_analysis` gained section 7 (every M2 kill attempt: diff, analysis, code per attempt,
  validation, feedback sent, kept version, next call), section 8 (`--compare-with`, validity / truncation /
  placeholders / MS against an earlier pilot), and keeps hand-written text below a marker when regenerating.
  `output_tokens` reports the cap logged with the calls instead of a fixed 2048. v2 reports regenerated with the
  same code. 296 tests pass.

**Open decisions (not acted on):**
1. Missed-target feedback: add the observed behaviour (input and returned value on the mutant)? Changes M2's repair
   message only; would be a new rule (D26).
2. Repair after `missed_target`: keep (costs 1 call per target, kept version is usually the first) or drop?
3. Run seeds 2 and 3 on the 3 pilot tasks before M6 to see whether HumanEval/64 16/21 vs 20/21 is sampling noise.

## M5 — 3-task pilot results (2026-12-11)

Run: `results/m5_pilot_small/` (HumanEval/64, 32, 96; qwen2.5-coder:7b via Ollama 0.40.16; B = 15, k = 2, r = 1,
run seed 1). Four invocations in `manifest.json`: the pilot was interrupted twice during HumanEval/64 and resumed;
the finished cells list the interrupted attempts. Full analysis, generated from the saved files only (no model
calls, no test runs): `results/m5_pilot_small/analysis.md`, by
`python -m mgtg.analysis.pilot_analysis --out results/m5_pilot_small` (`src/mgtg/analysis/pilot_analysis.py`,
tests in `tests/test_pilot_analysis.py`). Mutant diffs there are rebuilt with mutmut's generator from the saved
`solution.py`; 11 of 11 match the diffs saved in the kill-mutant prompts.

**Facts measured** (all from `analysis.md` / the cell files; 3 tasks, one seed, so no statistics):
- MS (M0 / M1 / M2): HumanEval/64 20/21 for all three; HumanEval/32 41/48 / 36/48 / 36/48; HumanEval/96 19/20 for
  all three. Calls M1 / M2: 15/10, 15/15, 15/3. M2 stopped with `all_survivors_targeted` on 64 and 96.
- M2 trajectory: HumanEval/64 0.762 (initial suite, 2 calls) → 0.762 (round 1, both tests rejected) → 0.952 (round 2:
  one accepted test killed its target and 3 more mutants). HumanEval/32 stays 36/48 through all 3 rounds (6 targets:
  3 tests kept but missed their target, 3 rejected). HumanEval/96 19/20 from the start; the only survivor
  (count_up_to#17, `is_prime = False → None`, falsy like False) was targeted once and missed.
- M1 has no intermediate mutmut run. Its initial phase is byte-identical to M2's on all 3 tasks (cache replay, D22),
  so M2's round-1 measurement is also M1's MS after the initial phase: 0.762 → 0.952 final (64), unchanged on 32 and 96.
- Consistency: 1 M2 test was `accepted` (kills its target); its target is killed in M2's final run. 0 mismatches.
- Mutants surviving M0, M1 and M2 (candidates for E, D8): 9 (64: 1, 32: 7, 96: 1). HumanEval/32: 5 mutants are
  killed by M0 but by neither M1 nor M2 (find_zero#16, #17, #19, #20 change the interval-doubling loop; #29
  `* → /` in the bisection test); diffs in `analysis.md` section 6.
- Validity (RQ2 view): M1 55 tests, valid on first attempt 14 (25%), after repair 22 (40%). M2 26 tests, 11 (42%) →
  17 (65%). **M1's follow-up calls (`m1_more_v2`) are the weak spot:** 3 of 40 tests valid on first attempt;
  25 fail with `NameError` because the test omits `from solution import ...` (each test becomes its own file).
  The initial-suite prompt (`m1_suite_v2`) has a worked example with the import; `m1_more_v2` has only the rule.
  Likely cause, not tested. Other categories: 5 literal `\n` syntax errors (unchanged by repair), 5 module-level
  asserts (all 5 became NameErrors after repair), wrong expected values (most common after repair).
- Output cap: 6 requests hit `done_reason = length` (2048 tokens), all in M2 kill-mutant calls: 3 first answers + 3
  format repairs with the same seed, each of which degenerated again. 6 budget units and 1262 s of model time, no
  usable test. Patterns (classified by code over the last 40 lines): growing asserts 2 (HumanEval/64), repeating
  identical asserts 2 (HumanEval/32, 55 asserts), repeating comment boilerplate 2 (HumanEval/32; the format repair
  echoed the prompt's instructions as comments). The v2 rule "at most 5 asserts" did not prevent it.
- **Per-call latency** (logged `latency_s`, cache hits at their originally logged latency):
  M1 45 calls, mean 15.5 s, median 9.1 s, max 57.6 s. M2 28 calls, mean 57.4 s, median 17.2 s, max 265.1 s;
  without the 6 cap hits M2 is 22 calls, mean 15.7 s, median 11.1 s. Generation speed about 10–12 output tokens/s
  for both. So M2's higher time per cell in `table.md` comes from the cap hits, not from longer normal calls.
- Time projection in `table.md` (117.5 h sequential for the open model, 164 CUTs x 3 seeds) is based on these
  3 cells, including the cap hits.

**Decisions after the pilot (2026-12-11): D23, D24, D25 applied.**
- D23 applied: `m1_suite_v3`, `m1_more_v3`, `m2_kill_mutant_v3`, `repair_v3` (v2 / repair v1 are in git history)
  all end with the same example structure, whose `test_code` starts with `from solution import $entry_point`.
  m1_suite's earlier `clamp` example (different module) is replaced by it; no other rule changed. Template names
  live in `mgtg.llm.prompts` (`SUITE_PROMPT`, `MORE_PROMPT`, `KILL_PROMPT`, `REPAIR_PROMPT`). The repair prompt
  now also needs `entry_point`. Not yet run against a model.
- D24 applied in `LLMClient.generate` (shared by Ollama and Anthropic): a parse failure with stop reason
  `length`/`max_tokens` returns at once with `truncated=True`, no format repair. Logged per call
  (`"truncated": true` in llm_calls.jsonl), per test (attempt status `truncated`, reject reason `truncated`),
  and per cell (`llm.truncated_calls`). A parseable answer that happens to end at the cap is still used.
  The echo-shortening of truncated answers in the format repair is removed (it can no longer happen).
- D25 report: `results/m5_pilot_small/output_tokens.md` (`python -m mgtg.analysis.output_tokens --out
  results/m5_pilot_small`). Live calls only, successful = parsed and not capped, nearest-rank percentiles.
  m2 kill: 8 successful, median 161, p90 268, p95 268, max 268 → proposed cap 576.
  repair: 41 successful, median 77, p90 87, p95 95, max 106 → proposed cap 192.
  Suite calls keep 2048.
- **D25 approved with different values and applied:** output caps m2 kill = **1024**, repair = **512**,
  m1 suite / m1 more = **2048**, identical for both models (`generation.output_caps` in config.yaml; a format
  repair uses the cap of the call it repairs). Reasoning: the caps are derived from v2 open-model data only
  (8 successful kill calls, max 268 tokens; 41 successful repair calls, max 106 tokens), so they are set at
  about 4-5x the observed max instead of 2 x p95 (576 / 192). Since D24 removed the format repair after a
  truncation, a valid answer cut by a tight cap would be lost outright. **Re-check after the v3 pilot and the
  first Haiku calls. Rule: if any non-degenerate answer is cut off, raise the cap for that purpose.**
  Implementation: `GenSettings.output_cap_for(purpose)` → `LLMClient.generate(max_output_tokens=...)` → Ollama
  `num_predict` / Anthropic `max_tokens` for that request; the cap is in the cache key and logged per call.
  `models.*.num_predict` / `max_tokens` (2048) remain the client defaults for requests that name no cap.
- Pilot report (`mgtg.analysis.pilot_analysis`) section 5b: per method and purpose, calls, truncated calls,
  logged cap, generated tests, and generated tests with an unfilled D23 placeholder (`<input>`, `<expected>`,
  `test_<behaviour>`, ...). v2 pilot: 6 truncated (3 kill + 3 format repair), 0 of 123 tests with a placeholder
  (v2 had no placeholder example; the number matters for v3).
- Anti-repetition beyond D23/D24: no change.

**Next step (not started):** re-run the 3-task pilot with the v3 prompts and D24 into a new folder (same tasks,
same seeds). The prompt text changed, so no call can be replayed from the cache; it runs live.
```
.venv/bin/python -m mgtg.generators.pilot --n-tasks 3 --select-seed 1 --seed 1 --out results/m5_pilot_small_v3
```

## M5 — state (paused 2026-11-11, committed locally, not pushed)

**Finished (code):**
- `src/mgtg/generators/common.py`: call budget (every call counts, format repairs only while they fit in
  B), per-test validation + repair pipeline shared by M1 and M2 (static check, passes on original, for
  M2 fails on the target; up to r repairs with the error fed back; D3 keep rule), duplicate-name
  renaming, suite files in `<workspace>/gen/<run_id>/<label>/`, final fresh mutmut evaluation, per-cell summary
  (tests accepted / missed target / rejected with reason / repaired; calls, tokens, cache hits,
  truncated and timed-out calls; wall clock, validation and mutmut time).
- `src/mgtg/generators/m1_baseline.py`: initial suite + "more" calls until B is spent (D19).
- `src/mgtg/generators/m2_mutation_guided.py`: initial suite as M1, then rounds of mutmut → up to k
  seeded-random survivors not targeted before (D18) → one kill call each → validation/repair; stops on no
  survivors, all survivors targeted, or B used up. An empty suite counts as "all mutants survive" (mutmut
  itself refuses to run without tests, verified).
- `src/mgtg/generators/pilot.py`: seeded task selection, resumable M0/M1/M2 cells, table + projections
  built only from the saved cell files.
- LLM layer: a timed-out request counts as one call and is logged instead of crashing the cell; a
  truncated answer is echoed shortened in the format repair; per-call seeds (D22).
- Validation: one generated file = exactly one test (other `test*` functions / `Test*` classes rejected
  statically); parametrized tests are recognised (before, `test_x[1-2]` was reported as missing).
- Prompts bumped to `m1_suite_v2`, `m1_more_v2`, `m2_kill_mutant_v2` (short-test rule: at most 5 asserts,
  short literals, no series of growing inputs); `repair_v1` now names the rejected test and asks for one
  corrected test. v1 stays in git history (the M3 smoke log references its SHA).
- Tests: `tests/test_generators.py` (17 tests, scripted fake LLM, real sandbox and mutmut) passed; the
  full suite was re-run on 2026-12-03 after all changes: 225 passed.

**Facts measured in M5 (from logs under `results/runs/`, git-ignored):**
- Ollama `prompt_eval_count` is **not** reduced by its prompt-prefix cache: the same 1138-token prompt
  reported 1138 tokens cold and warm (only `prompt_eval_duration` dropped, 7.9 s → 0.06 s). Open item closed.
- qwen2.5-coder:7b at default sampling sometimes degenerates into a series of asserts with growing
  literals until the output cap (seen 4 times on HumanEval/80 with the v1 prompts: 3792 tokens before a
  300 s timeout, then three answers cut at 2048 tokens taking 197–224 s each). Generation speed in the
  Ollama log: about 12.8 tokens/s. The v2 prompt rule targets this; whether it helps is not measured yet.

**How far the pilot got:** the 10-task pilot (`results/m5_pilot/`) was **never started**; there are no
pilot results. Only two dry runs on HumanEval/80 with `--B 4`, output in the session scratchpad (not
kept), both with the v1 prompts and the old single seed:
- run `20261111T130936Z_m5_pilot`: M1 made 2 calls, the 3rd timed out after 300 s and crashed the run
  (led to the timeout handling above);
- run `20261111T131947Z_m5_pilot`: M0 cell and M1 cell finished (4 of 4 calls, 6 tests: 4 accepted,
  2 rejected; 444 s), M2 stopped by me after 3 calls (2 of them cache hits).
- The interrupted command ran the test suite before a third dry run and was killed during the tests.
Because the prompts are now v2 and seeds are derived per call, **none of these calls can be replayed from
the cache**. The pilot will start from zero.

**Selected pilot tasks** (`select_tasks`, census subset MS(M0) < 1 and >= 10 mutants: 68 candidates,
`random.Random(1)`): HumanEval/64, 32, 96, 51, 154, 131, 89, 94, 116, 80.

**To run** (from the repo root, with `ollama serve` running): the 3-task command below. It is resumable: every
finished cell is saved to `<out>/cells/<task>__<method>.json` and skipped on the next start; calls inside an
unfinished cell are replayed from the response cache (`results/cache/open/`, keyed by prompt, seed and
options). Add `--report-only` to rebuild table and projections from the saved files.

**Decisions taken in M5, for your review** (values in `config.yaml`):
| ID | Decision | Reason |
|---|---|---|
| D18 | M2 targets each surviving mutant at most once (+ r repairs), `generation.max_targets_per_mutant: 1`; M2 also stops when every survivor has been targeted. | Without it, (possibly) equivalent mutants would absorb the remaining budget with identical attempts. |
| D19 | M1 always spends the whole budget B. | M1 has no stop signal that does not use mutation information; using mutmut to stop it would leak mutants into the baseline. Consequence: M1 often makes more calls than M2, which is reported in cost per killed mutant. |
| D20 | 5 tests requested per M1 call (`generation.tests_per_call: 5`). | Same as the M3 smoke test; keeps answers well below the output cap. |
| D21 | Output cap 2048 tokens for both models (`num_predict`, `max_tokens`, was 4096); LLM request timeout 600 s (was 300). | Normal 5-test answers were 452 tokens; runaway answers took over 300 s at 4096. Same cap for both models for fairness. |
| D22 | Per-call seed `run_seed * 1000 + call_seq` (run seeds stay 1, 2, 3). | With one fixed seed, a repeated identical prompt gets the identical answer, so M1's "more" calls after a failure would repeat it until B is gone. Still reproducible; M1 and M2 send the same first request. |
| D23 | The four task templates (`*_v3`) show the same example structure, including `from solution import <entry_point>`. No other new rules. | Pilot: 25 of 40 M1 follow-up tests failed with NameError (missing import); only `m1_suite_v2` had an example with the import. A handicapped M1 would bias RQ1. |
| D24 | No format repair after an answer stops at the output cap; the call counts toward B, is logged as `truncated`, the generator moves on. Both providers, both methods. | Pilot: 3 of 3 format repairs after a cap hit degenerated again (same seed), wasting one budget unit and 140-258 s each. |
| D25 | Output cap per purpose, same for both models: m2 kill 1024, repair 512, m1 suite / more 2048 (`generation.output_caps`). Re-check after the v3 pilot and the first Haiku calls; raise a purpose's cap if any non-degenerate answer is cut off. | Cap hits cost most of M2's time in the pilot. Derived from v2 open-model data only (8 kill / 41 repair successes, max 268 / 106 tokens), so set at ~4-5x the observed max rather than the proposed 2 x p95 (576 / 192): after D24 a cut-off valid answer is lost, not repaired. |
| D26 | Concrete missed-target feedback (M2 only): kill-template rule "use a new input"; the repair after a missed target names the entry-point calls of the missed test (ast, max 5); generic text as fallback; repair kept (r = 1). Details: "M5 — decisions D26-D28". | v3: M2 killed 0 of 12 targets; all 5 HumanEval/64 kill answers reused `'ACEDY'` from the current tests. |
| D27 | Equal budget use: after every survivor has been targeted, M2 spends the rest of B on M1-style "more" calls; phase logged per call; MS at end of targeting recorded. | v3: M2 used 12 and 4 of 15 calls on HumanEval/64 and /96; M1 always 15. |
| D28 | Float tolerance line in all four task templates (v4). | v3: 6 of 6 first kill answers on HumanEval/32 compared a float with 1.0 exactly or one-sidedly. |

**Re-check on 2026-12-03** (no pilot generation, no paid calls):
- Full test suite: 225 passed (235 after the changes below).
- Ollama 0.40.16, one tiny request with the pilot's `num_ctx` = 16384. `ollama ps`: 5.5 GB,
  PROCESSOR `100% GPU`, context 16384. Machine: Apple M2, 16 GB; with the model loaded 21% memory free and
  1760 of 2048 MB swap used. No thermal warning was recorded at that moment (idle, not under load).
- Ollama's documented defaults (https://docs.ollama.com/modelfile, PARAMETER table, read 2026-12-03):
  temperature 0.8, top_p 0.9, top_k 40. `DefaultOptions()` in
  https://raw.githubusercontent.com/ollama/ollama/v0.40.16/api/types.go gives the same three values.
  `/api/show` reports no Modelfile parameters for qwen2.5-coder:7b. These are documented values; the running
  server does not report the values it uses. See D16.

**The 10-task pilot is dropped (decided 2026-12-03).** The 3-task pilot replaces it as the end-to-end check and
timing measurement before M6. Text about the 10-task pilot in this section is history.

**3-task pilot (prepared, not started):** 3 tasks, B = 15, run seed 1, Ollama. `--n-tasks` and `--out`
already exist, so no code changed. `--n-tasks 3 --select-seed 1` was checked to pick HumanEval/64, 32, 96,
the first three of the 10. (`random.sample` does not guarantee a shared prefix for different sizes; this
was checked by running `select_tasks`.)
```
.venv/bin/python -m mgtg.generators.pilot --n-tasks 3 --select-seed 1 --seed 1 --out results/m5_pilot_small
```
Planned: 9 cells (3 x M0/M1/M2). M0: 0 calls. M1: 45 calls (15 per task, D19). M2: at most 45. Total at
most 90 budgeted calls. M2's initial phase per task (first call, plus its repairs if the prompts match) equals M1's, so
it is replayed from the cache (it still counts toward B).

**Changes before the 3-task pilot (2026-12-03):**
- Timing: `timing.wall_clock_s` is the measured time. `timing.uncached_equivalent_s` = wall clock + the originally
  logged latency of every cache hit (before: wall clock with LLM time replaced by model latency). The LLM
  block also has `live_latency_s` and `cached_latency_s`. Table, summary and projections report both times;
  projections use the uncached equivalent. Budget counting is unchanged (a cache hit is one call).
- Suite dirs are now `<workspace>/gen/<run_id>/<label>/` with a unique run id per invocation. An existing
  dir is refused (`FileExistsError`), never deleted. The response cache is still shared between runs.
- Interruption and resume (same command, same `--out`): every start gets a new run id (in `manifest.json`).
  Finished cells are skipped. The unfinished cell restarts from the beginning under the new run id; its
  answered calls replay from the cache. Its partial suite dir is moved to
  `<workspace>/gen/_interrupted/<old run_id>/<label>/`, based on `<out>/attempts.jsonl` (also works after a
  crash or `kill -9`). The old logs stay in `results/runs/<old run_id>/`, and the finished cell lists them
  in `interrupted_attempts`. Cell, manifest and selection files are written atomically. Ctrl+C now kills the running
  pytest/mutmut process group (`kill -9` on the pilot cannot). A lock refuses a second pilot on the same `--out`.
  - A request in flight at the interruption is neither cached nor logged; it is sent again and does not count toward B
    of the restarted cell.
  - Replay needs identical prompts. A repair prompt containing unstable text (e.g. an object address in an
    assertion message) misses the cache, and that call and those depending on it run live.

## M4 — what was done

- `src/mgtg/validate/ast_filter.py`: the allowlist filter (D11 plus the refinement row below).
  `check_code(code, policy)` returns `FilterResult` with every violation (rule id, detail, line) and a
  `reason` string that M5 feeds back to the model on repair. The policy comes from `config.yaml`
  (`validation.*`). Rules: syntax, import allowlist (no relative imports), blocked names (used at all, not
  only called, so `f = eval` is caught too), dunder names, dunder attributes, string constants containing
  `__word__`, getattr/setattr/delattr/hasattr with non-constant names, blocked attribute names,
  blocked fixtures, and module-level statements that would run at import time.
- `src/mgtg/validate/sandbox.py` (extended): the child process now also gets `RLIMIT_CPU` (test timeout
  plus a margin) and `RLIMIT_FSIZE` (64 MB) through `preexec_fn`, on top of the temp copy, the hard
  wall-clock timeout that kills the process group, and the minimal environment. **Not covered at OS
  level:** network access. Network modules are kept out by the import allowlist, and the environment has
  no proxy or credential variables. macOS has no supported per-process network sandbox.
- `src/mgtg/validate/checks.py`:
  - `static_check` (filter + "defines `def <test_name>`")
  - `passes_on_original` (the named test ran and passed on the real `solution.py`)
  - `fails_on_mutant` (via mutmut's trampoline and `MUTANT_UNDER_TEST`; a timeout on the mutant counts
    as a kill, consistent with D7)
  - `is_flaky` (n = 3 runs on the original; flaky if per-test outcomes differ)

  Every check runs the static filter first and **never executes code that fails it**. Failed checks
  return a short `reason` for the repair prompt.
- Tests:
  - 9 realistic good tests pass the filter.
  - 35 malicious or unsafe tests are rejected, each with the expected rule. Examples: os/subprocess/
    socket/shutil/pathlib/requests/urllib/ctypes/importlib/builtins imports, `__import__`, eval/exec/
    compile/open, `globals()['__builtins__']`, the `().__class__.__bases__` escape, `getattr` with
    dunder or computed names, format-string leaks, `tmp_path`/`monkeypatch`, `pytest.importorskip`,
    top-level code.
  - A malicious test is blocked before execution: its side-effect marker file is never created.
  - An infinite loop is killed by the timeout.
  - The file-size limit stops a large write.
  - The CPU and file-size limits are visible inside the child.
  - Kill and no-kill checks run on real mutmut mutants.

## M3 — what was done

- `src/mgtg/llm/dto.py`: Pydantic DTOs `GeneratedTest {test_name, test_code, target_behavior}`,
  `TestSuiteResponse {tests[1..10]}` and `KillMutantResponse {analysis, test}`. In the last one,
  `analysis` comes first so the model reasons before writing the test, a light chain of thought that is
  kept in the logs. `wire_schema()` turns a DTO into the structural JSON schema used for constrained
  decoding: refs inlined, `additionalProperties: false`, every field required. Patterns and length limits
  are enforced by Pydantic after the response arrives.
- `src/mgtg/llm/base.py`: `LLMClient.generate(messages, response_model)` returns `LLMResult` (parsed DTO
  or None, raw texts, usage summed over attempts, error).
  - **One format-repair re-prompt** on malformed output. Every attempt counts as a call against B (D1).
  - **On-disk cache** keyed by the SHA-256 of (provider, model, temperature, seed, messages, schema,
    provider options), stored in `results/cache/` (git-ignored). Cache hits keep the original token counts
    and are logged with `cached: true`.
  - **JSONL log** in `results/runs/<run_id>/llm_calls.jsonl`, one line per attempt: prompt messages, prompt
    file name and SHA-256, raw output, parsed DTO or parse error, tokens, latency, stop reason, warnings,
    provider metadata.
- `src/mgtg/llm/ollama_client.py`: plain HTTP `POST /api/chat`, fields checked against the Ollama API
  docs. `format` = wire schema. `options` = temperature, seed, `num_ctx` (always sent, D12),
  `num_predict`. It warns and logs at >= 90% of `num_ctx` or when done_reason is `length`.
- `src/mgtg/llm/anthropic_client.py`: SDK `messages.create` with `output_config.format` json_schema. No
  temperature and no seed are sent (see D16). The key comes from the environment / `.env` only and is
  never logged; a test checks that. The SDK client is created lazily, so constructing the class needs no
  key. Tests use a fake SDK object. **No real Anthropic call was made in M3.**
- `src/mgtg/llm/prompts/*.md`: versioned templates. `m1_suite_v1`, `m1_more_v1` (M1 extra calls without
  mutant information), `m2_kill_mutant_v1` (original code + mutant diff + current tests → ONE test),
  `repair_v1` (validation error fed back, used in M5), `format_repair_v1`. Every task prompt says that
  the text inside the code/diff/test tags is data and that instructions found inside it must be ignored
  (prompt-injection awareness). The M1 prompt has one few-shot example for an unrelated function.
- `src/mgtg/llm/factory.py` builds clients from config. `src/mgtg/llm/smoke.py` makes one M1 request. Its
  paid path refuses to run without `--i-approve-paid-call` and prints the planned calls and a token
  estimate first.
- **Real Ollama call** (qwen2.5-coder:7b, HumanEval/0, seed 1): a valid DTO on the first attempt, 5 tests.
  Tokens and latency are in `results/runs/20261111T112712Z_smoke_ollama/llm_calls.jsonl` (git-ignored
  raw log, to be uploaded to the course Drive).
- Ollama status at M3: server 0.40.16 started locally with `ollama serve`. `ollama list` shows
  `qwen2.5-coder:7b` (Q4_K_M, context length 32768).

## Census (no LLM) — mutmut with M0 tests on all 164 HumanEval workspaces

Command: `python -m mgtg.mutation.census`. Data: `results/m2_census.json`. The values below are copied
from its `summary`. Run on 2026-11-11, 8 CPUs, mutmut default `--max-children`.

| Quantity | Value |
|---|---|
| Mutants per CUT (min / median / mean / max) | 0 / 13 / 16.7 / 64 |
| Mutants in total | 2736 (killed 2423, timeout 34, survived 279) |
| CUTs with 0 mutants (MS undefined) | 4 (HumanEval_16, _22, _23, _27) |
| CUTs with MS(M0) < 1 | 75 of 164 |
| CUTs with >= 5 mutants (of these, MS(M0) < 1) | 138 (74) |
| CUTs with >= 10 mutants (of these, MS(M0) < 1) | 108 (68) |
| Total runtime | 324 s (about 2.0 s per CUT on average; CUTs with timing-out mutants take 15–31 s) |

Findings while running it:
- **mutmut 3.8.1 generates no mutants** for four one-line solutions (`return len(string)` and similar).
  It then exits with code 1 and "could not find any test case for any mutant". The runner now reports
  this case as status `no_mutants`, not as an error. If mutants exist but no selected test reaches any of
  them, mutmut exits the same way with every result `null`. The runner reports those mutants as
  `no_tests`, which is mutmut's own status for unreached mutants, and D7 maps that to survived.
- The number of `timeout` mutants changed between two census runs (38, then 34). The survivor count stayed
  the same (279), so mutants only moved between timeout and killed, which both count as killed under D7.
- Runtime per CUT is about 3× the pilot mean, because the first 5 workspaces are small. Updated mutmut-only
  estimate for the full HumanEval experiment: about 1.7 h (M2 stops after one round) to about 8.7 h
  (M2 uses all its budget-bounded rounds), using the 3,116 to 15,908 mutmut runs from the M2 estimate.
- **N = 10** for the subset "CUTs with >= N mutants" (D5), approved 2026-11-11 and set in config. Reasons: it keeps 108 CUTs (66%) and 68 of the 75 CUTs with MS(M0) < 1. One mutant moves MS
  by at most 0.1, compared with up to 0.2 at N = 5 and 0.33 at N = 3. N = 15 would keep only 79 CUTs.
- The 4 zero-mutant CUTs have no defined MS. They are excluded from every MS comparison and reported as
  a count.

## Decisions and deviations from the midterm report

Decided on 2026-11-11 after the kick-off review. They override Section VIII of the report where they differ.
Later decisions are recorded in the sections above, with their reasons: D18-D34 in the M5 and M6 sections, D35-D40 in
sections of their own. CLAUDE.md lists all of them.

| # | Decision | Report said | Reason |
|---|---|---|---|
| D1 | Every LLM call, including repair calls, counts toward B for M1 and M2. **B=15, k=2, r=1.** | B=10 planned; k, r unspecified | With B=10, k=3, r=2 a single M2 round could use all calls, so the loop would never repeat. Counting repairs keeps the budget fair. |
| D2 | M1 gets the same validation (AST filter + pass-on-original) and the same repair loop. Failing tests are dropped one by one. First-attempt and post-repair validity are logged per test. | Validation/repair described only for M2 | Without this, M1 vs M2 would mix up the effect of mutation feedback with the effect of repair. Per-test logging is needed for RQ2. |
| D3 | A test that passes on the original but does not kill its target mutant is **kept** and logged as `missed target`. | Unspecified | It is still a valid regression test and may kill other mutants. Dropping it would throw away budget already spent. |
| D4 | Survivors are chosen seeded-random. mutmut runs again once per round, not after every test. | Unspecified | Reproducible selection, and bounded mutmut cost. |
| D5 | Accept the HumanEval ceiling effect. The analysis also reports the subsets "M0 MS < 100%" and "CUTs with >= N mutants" (`analysis.min_mutants_N`). | Not discussed | Short functions give few mutants and many CUTs reach 100% without feedback. Ties lower the power of the Wilcoxon test. |
| D6 | **Superseded by D16 (sampling part).** temperature = 0.2, seeds 1–3. The seed goes to Ollama. Anthropic has no seed parameter, and this is logged. | "fixed temperature" | At temperature 0 the three runs would be near-identical and say nothing about variance. |
| D7 | Status mapping: killed / timeout / segfault / suspicious → killed (timeout and suspicious also reported separately). no_tests → survived. | Not specified | mutmut 3.8.1 reports six statuses. MS needs a fixed binary mapping. |
| D8 | E (possibly equivalent mutants) is computed only at analysis time, across all final runs including M0. | "survives every suite of every method" | E changes as runs are added, so computing it earlier would give inconsistent scores. |
| D9 | Calls and tokens per killed mutant are reported for both models. Dollars only for the closed model. | "cost per killed mutant" | The local model has no dollar cost. |
| D10 | Real-world CUT unit = function. Selection rule decided in M9. | Module, 100–500 LOC | At module level, k and B would touch only a tiny share of hundreds of mutants. |
| D11 | AST filter is an **allowlist** of imports (pytest, solution, math, re, itertools, functools, collections, string, typing, decimal, fractions), plus blocking dunder access, getattr with dunder strings, open, eval, exec, compile, `__import__`. The sandbox stays the real boundary. | Denylist (os, subprocess, socket, shutil, write-mode open) | Denylists are easy to bypass. |
| D12 | Ollama `num_ctx` set explicitly (16384). Prompt and response tokens are logged, with a warning near the limit. | Not discussed | Ollama's default context silently truncates long M2 prompts. |
| D13 | Python 3.11 (`/Library/Frameworks/Python.framework/Versions/3.11`, reports 3.11.0). Git repo initialised. | Python 3.11 | The machine's default `python3` is 3.15.2, so the venv must be created with `python3.11`. |
| D14 | mutmut==3.8.1. Single-mutant checks run pytest inside `mutants/` with `MUTANT_UNDER_TEST=<name>`, which the sandbox passes through explicitly. Result caching is tested in M2, with a fallback to a fresh `mutants/` dir per evaluation. | mutmut, version unspecified | 3.x has no 2.x-style CLI flags. Config lives in `[tool.mutmut]`, and the mutant to run is chosen with an env var (verified on a toy project). |
| D15 | HumanEval/38, /50, /53: each converted M0 test starts with `random.seed(0)` (`subjects.humaneval.m0_random_seed`). Applied automatically to every check that uses the global `random` without a seeded `random.Random(...)`. | M0 = HumanEval tests as given | Their checks draw new random inputs on every run, so whether M0 kills a mutant could change between runs. A fixed seed keeps the same kind of inputs and makes M0 reproducible. M0 re-checked after the change: all workspaces still pass (`results/m1_workspaces.json`). |
| D16 | **No temperature is sent to either model** (`generation.temperature: null`). Both run at their provider's default sampling. Logs record `sampling: provider default` and what each API reports: Ollama `/api/show` gives no Modelfile parameters for qwen2.5-coder:7b, so its runtime defaults apply and the API does not report their values; the Anthropic API reports no defaults. Seeds 1–3 are still sent to Ollama. | D6: temperature 0.2 for both models | The pinned SDK (`anthropic==2.3.0`, API version 2026-10-21) rejects any temperature, and Claude Haiku 5.5 rejects non-default sampling values. A shared setting is only possible at the providers' defaults. **Documented defaults** (retrieved 2026-12-03, in `config.yaml` `models.*.documented_sampling_defaults`, logged with every call and, for the open model, in the pilot manifest): Ollama temperature 0.8, top_p 0.9, top_k 40 (https://docs.ollama.com/modelfile). Anthropic: **no default stated**; the Messages API reference (https://platform.claude.com/docs/en/api/messages/create) does not list temperature, top_p or top_k, and https://platform.claude.com/docs/en/models/haiku-5-5/whats-new-haiku-5-5 says to omit them. **Threat to validity:** the open model's defaults are documented (but not reported by the running server), the closed model's are not, so it cannot be checked whether both models sample alike. Part of any open-vs-closed difference (RQ3) may come from sampling, not the model. Within one model, M1 and M2 still use identical settings, so RQ1 is unaffected. |
| D17 | Thinking **disabled** for the closed model (`models.closed.thinking: disabled`; allowed on Haiku 5.5 at effort ≤ high, effort left at the API default). | Not specified | Parity with the open model, which has no reasoning mode, and lower output-token cost. "Thinking enabled" is a possible small ablation later. |
| D11 (refinement, M4) | Same allowlist, plus: blocked names `globals, locals, vars, breakpoint, input, exit, quit`; no string constant containing `__word__`; getattr/setattr/delattr/hasattr only with a constant name; blocked attribute names (`write_text, write_bytes, unlink, rmdir, mkdir, makedirs, touch, rename, chmod, chown, symlink_to, hardlink_to, open, system, popen, importorskip`); blocked fixtures (`tmp_path, tmpdir, tmp_path_factory, tmpdir_factory, monkeypatch, request, pytestconfig, pytester, testdir`); only imports, definitions, assignments, docstrings and an `if __name__ == "__main__"` guard at module level. All lists are in `config.yaml`. | Denylist of os/subprocess/socket/shutil, write-mode open | Closes known bypasses of a plain import/dunder filter: `globals()['__builtins__']`, `getattr(x, '__class__')`, format strings, string annotations evaluated by `typing.get_type_hints`, pytest fixtures that give filesystem access without any import, and `pytest.importorskip('os')`. |
| D5 (update) | N = 10 for the subset "CUTs with >= N mutants" (`analysis.min_mutants_N`). CUTs with zero mutants are excluded from MS comparisons and reported as a count. | — | Chosen from the census (`results/m2_census.json`): keeps 108 of 164 CUTs, including 68 of the 75 with MS(M0) < 1. One mutant moves MS by at most 0.1. |

## Open items

- (closed in M5) Ollama `prompt_eval_count` is not reduced by its prefix cache (measured; see M5).
- (closed 2026-12-11) M5 3-task pilot run and analysed; see "M5 — 3-task pilot results".
- D25 caps (kill 1024, repair 512, suite 2048): open-model re-check done on the v3 pilot (no truncation); re-check
  after the first Haiku calls.
- (closed 2026-12-12) v3 pilot run and compared with v2; see "M5 — v3 pilot results".
- (closed 2026-12-12) M2 kill rate 0/12 in v3: decided as D26-D28; v4 pilot with seeds 1-3 next.
- (closed 2026-12-16) v4 pilot run and analysed; prompts frozen at v4; see "M5 — v4 pilot results".
- (closed 2026-12-16) D29 output caps approved and applied (suite 4096, repair 1024, kill 1024).
- (closed 2026-12-18) D30 secondary metric: `python -m mgtg.experiment.posthoc` (M6); run it after the main runs.
- (closed 2026-12-22) Haiku main run (closed_main): all 448 S64 cells finished.
- (closed 2026-12-25) Open main run (open_main): Qwen seeds 1, 2, 3 on S20, all 140 cells finished.
- open_main s1 done: 559 calls, 63 replayed from cache (2026-12-18 to 2026-12-23), 1 length-capped, 1 repeat-limit (D39).
- (closed 2026-12-26) Analysis (M7): E (D8), statistics as fixed in D37, tables and figures from cells.csv and posthoc.csv.
- (closed 2026-12-18) Closed-model pilot (dev set, seed 1) run and analysed; spend $0.0491.
- (closed 2026-12-18) D25 re-check on Haiku: the rule fired for kill calls; decided as D31 (kill cap 4096).
- (closed 2026-12-18) Refusal handling: decided as D32 (like D24 truncation).
- (closed 2026-12-18) Spend cap for the main closed-model run: D33, $3.50 at first, raised the same day to $4.00.
- (closed 2026-12-18) M6 subject sets: D34; selection committed before any run.
- (closed 2026-12-26) M8: self-mutation of the four core modules; see "M8".
- (closed 2026-12-26) M8: AST filter gap (SDD section 6.4), closed as D40.
- M8: `validation.sandbox_cpu_margin_s` in config.yaml is never read (`sandbox.py` uses its own default, also 5 s).
  Either wire it or remove it.
- D27 with zero survivors: M2 stops without the fallback (interpretation, to confirm).
- (closed 2026-12-22) HumanEval_39: excluded from the closed-model analysis (D36); no N or timeout change.
- M7: re-evaluate every final suite on a quiet machine (D35); list the kept HumanEval_39 cells and the reason
  for the exclusion in the report.
- The Anthropic smoke call (1 call, approved) is still pending until `.env` is ready.

- Ceiling effect already visible in the pilot: most of the 5 pilot CUTs have MS(M0) = 1 (see
  `results/m2_pilot.json`). This is expected (D5). The subset analysis will matter.
- mutmut's per-mutant timeout is internal (based on measured test durations). Our hard limit is the whole
  run (`timeouts_s.mutmut_run`). No mutant timed out in the pilot. To revisit if timeouts appear.
- HumanEval/129 is in wrapped mode only because its `check()` contains a bare `print` statement.
  Harmless; no change.
