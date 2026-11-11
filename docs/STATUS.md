# Project Status

Last updated: 2026-11-11 (end of milestone M0).

## Milestones

| Milestone | State |
|---|---|
| Prompt 0 — kick-off review | done |
| M0 — project skeleton | done |
| M1 — HumanEval workspaces | not started |
| M2 — mutation runner | not started |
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

## Open items

- Closed model id and its prices: `TBD` in `config.yaml` (to be fixed before experiments, needs approval).
- `analysis.min_mutants_N = 5` is a placeholder default; revisit after the M2 pilot.
- Ollama 0.40.16 is installed, but the server was not running at M0 time and `qwen2.5-coder:7b` has not
  been pulled yet (needed by M3).
- Check mutmut 3.8.1 result caching after tests change, and its timeout behaviour (M2).
- HumanEval source: plan is to download `HumanEval.jsonl.gz` from the openai/human-eval repository and
  record its SHA-256, instead of adding the heavy `datasets` dependency (M1).
- First git commit: not made yet. Waiting for your go-ahead.
