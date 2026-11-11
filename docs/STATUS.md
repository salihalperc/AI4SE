# Project Status

Last updated: 2026-11-11 (end of milestone M2).

## Milestones

| Milestone | State |
|---|---|
| Prompt 0 — kick-off review | done |
| M0 — project skeleton | done (commit 389742f) |
| M1 — HumanEval workspaces | done (8abe732, follow-up 925ff18) |
| M2 — mutation runner | done |
| M3 — LLM layer | not started |
| M4 — validation and safety | not started |
| M5 — generators M1/M2 | not started |
| M6 — experiment runner | not started |
| M7 — analysis | not started |
| M8 — own code quality + docs | not started |
| M9 — real-world modules, Pynguin, demo | not started |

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

## Decisions and deviations from the midterm report

Decided on 2026-11-11 after the kick-off review. They override Section VIII of the report where they differ.

| # | Decision | Report said | Reason |
|---|---|---|---|
| D1 | Every LLM call, including repair calls, counts toward B for M1 and M2. **B=15, k=2, r=1.** | B=10 planned; k, r unspecified | With B=10, k=3, r=2 a single M2 round could use all calls, so the loop would never repeat. Counting repairs keeps the budget fair. |
| D2 | M1 gets the same validation (AST filter + pass-on-original) and the same repair loop. Failing tests are dropped one by one. First-attempt and post-repair validity are logged per test. | Validation/repair described only for M2 | Without this, M1 vs M2 would mix up the effect of mutation feedback with the effect of repair. Per-test logging is needed for RQ2. |
| D3 | A test that passes on the original but does not kill its target mutant is **kept** and logged as `missed target`. | Unspecified | It is still a valid regression test and may kill other mutants. Dropping it would throw away budget already spent. |
| D4 | Survivors are chosen seeded-random. mutmut runs again once per round, not after every test. | Unspecified | Reproducible selection, and bounded mutmut cost. |
| D5 | Accept the HumanEval ceiling effect. The analysis also reports the subsets "M0 MS < 100%" and "CUTs with >= N mutants" (`analysis.min_mutants_N`). | Not discussed | Short functions give few mutants and many CUTs reach 100% without feedback. Ties lower the power of the Wilcoxon test. |
| D6 | temperature = 0.2, seeds 1–3. The seed goes to Ollama. Anthropic has no seed parameter, and this is logged. | "fixed temperature" | At temperature 0 the three runs would be near-identical and say nothing about variance. |
| D7 | Status mapping: killed / timeout / segfault / suspicious → killed (timeout and suspicious also reported separately). no_tests → survived. | Not specified | mutmut 3.8.1 reports six statuses. MS needs a fixed binary mapping. |
| D8 | E (possibly equivalent mutants) is computed only at analysis time, across all final runs including M0. | "survives every suite of every method" | E changes as runs are added, so computing it earlier would give inconsistent scores. |
| D9 | Calls and tokens per killed mutant are reported for both models. Dollars only for the closed model. | "cost per killed mutant" | The local model has no dollar cost. |
| D10 | Real-world CUT unit = function. Selection rule decided in M9. | Module, 100–500 LOC | At module level, k and B would touch only a tiny share of hundreds of mutants. |
| D11 | AST filter is an **allowlist** of imports (pytest, solution, math, re, itertools, functools, collections, string, typing, decimal, fractions), plus blocking dunder access, getattr with dunder strings, open, eval, exec, compile, `__import__`. The sandbox stays the real boundary. | Denylist (os, subprocess, socket, shutil, write-mode open) | Denylists are easy to bypass. |
| D12 | Ollama `num_ctx` set explicitly (16384). Prompt and response tokens are logged, with a warning near the limit. | Not discussed | Ollama's default context silently truncates long M2 prompts. |
| D13 | Python 3.11 (`/Library/Frameworks/Python.framework/Versions/3.11`, reports 3.11.0). Git repo initialised. | Python 3.11 | The machine's default `python3` is 3.15.2, so the venv must be created with `python3.11`. |
| D14 | mutmut==3.8.1. Single-mutant checks run pytest inside `mutants/` with `MUTANT_UNDER_TEST=<name>`, which the sandbox passes through explicitly. Result caching is tested in M2, with a fallback to a fresh `mutants/` dir per evaluation. | mutmut, version unspecified | 3.x has no 2.x-style CLI flags. Config lives in `[tool.mutmut]`, and the mutant to run is chosen with an env var (verified on a toy project). |
| D15 | HumanEval/38, /50, /53: each converted M0 test starts with `random.seed(0)` (`subjects.humaneval.m0_random_seed`). Applied automatically to every check that uses the global `random` without a seeded `random.Random(...)`. | M0 = HumanEval tests as given | Their checks draw new random inputs on every run, so whether M0 kills a mutant could change between runs. A fixed seed keeps the same kind of inputs and makes M0 reproducible. M0 re-checked after the change: all workspaces still pass (`results/m1_workspaces.json`). |

## Open items

- `analysis.min_mutants_N = 5` is a placeholder default; revisit after the M2 pilot.
- Ollama 0.40.16 is installed, but the server was not running at M0 time and `qwen2.5-coder:7b` has not
  been pulled yet (needed by M3).
- Ceiling effect already visible in the pilot: most of the 5 pilot CUTs have MS(M0) = 1 (see
  `results/m2_pilot.json`). This is expected (D5). The subset analysis will matter.
- mutmut's per-mutant timeout is internal (based on measured test durations). Our hard limit is the whole
  run (`timeouts_s.mutmut_run`). No mutant timed out in the pilot. To revisit if timeouts appear.
- HumanEval/129 is in wrapped mode only because its `check()` contains a bare `print` statement.
  Harmless; no change.
