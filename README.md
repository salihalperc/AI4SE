# Mutation-Guided LLM Unit Test Generation

COM4541 AI-Assisted Software Engineering, Ankara University — Project #27.

The project compares three ways of writing pytest unit tests for Python code: human-written tests (M0), an LLM that
sees only the code (M1), and an LLM that is also shown the mutants its tests failed to kill (M2). The main metric is
the mutation score, measured with mutmut.

| Document | Contents |
|---|---|
| `docs/Midterm_Report.pdf` | Method and research questions |
| `docs/SRS.md` | Requirements and the tests that check them |
| `docs/SDD.md` | Architecture, M2 loop, data formats, security design and known gaps |
| `docs/STATUS.md` | Milestones, decisions D1-D40 with reasons, deviations from the report |

## Setup (macOS / Linux)

Requires **Python 3.11** and, for the open model, [Ollama](https://ollama.com).

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock       # exact environment of the experiments
pip install --no-deps -e .             # makes `python -m mgtg...` work
```

`requirements.txt` lists only the direct dependencies, also pinned.

```bash
ollama serve &                         # if Ollama is not already running
ollama pull qwen2.5-coder:7b
cp .env.example .env                   # only for the closed (paid) model: set ANTHROPIC_API_KEY; never commit .env
```

All settings are in `config.yaml`, including the Ollama address (`models.open.base_url`).

## Run each stage

Run the commands from the repository root, in this order. Every stage can be repeated; long runs resume with the same
command.

| # | Stage | Command | Output |
|---|---|---|---|
| 1 | Build the HumanEval workspaces and verify M0 | `python -m mgtg.subjects.humaneval` | `workspaces/humaneval/`, `results/m1_workspaces.json` |
| 2 | Mutation census with M0 tests | `python -m mgtg.mutation.census` | `results/m2_census.json` |
| 3 | Fix the subject sets | `python -m mgtg.experiment.selection` | `results/experiment/selection.json` (already committed; a different result is refused) |
| 4 | Main run, open model | `python -m mgtg.experiment.runner --model open --seeds 1 --run-name open_main` (then seeds 2, 3) | `results/experiment/open_main/` |
| 5 | Main run, closed model (**paid**) | `python -m mgtg.experiment.runner --model closed --seeds 1 2 3 --run-name closed_main --exclude-cuts HumanEval_39` | `results/experiment/closed_main/` |
| 6 | Re-evaluate final suites, MS vs calls | `python -m mgtg.experiment.posthoc --run-name closed_main --exclude-cuts HumanEval_39` | `posthoc/` and `posthoc.csv` in the run's directory |
| 7 | Statistics, tables, figures | `python -m mgtg.analysis.m7` (needs stage 6 for both runs) | `results/analysis/` |

Stage 5 only prints an estimate and stops. It sends requests only if you add `--i-approve-paid-call`, and it stops at
the spending cap in `config.yaml`. HumanEval_39 is excluded because its mutation analysis exhausts the memory (D36).

Try the model layer alone (one call, logged to `results/runs/<run_id>/`):

```bash
python -m mgtg.llm.smoke --provider ollama --task HumanEval/0
```

The dataset is committed at `data/humaneval/HumanEval.jsonl.gz` (MIT license, OpenAI) and checked against a SHA-256 in
`config.yaml`.

## Demo

Replays one cell of the experiment step by step: every call, the generated tests, the filter and test verdicts, the
targeted mutant, and the mutation score after each call. The model's answers come from the response cache
(`results/cache/`); the filter, the tests and mutmut run live. It needs no Ollama, no network and no API key, and costs
nothing.

```bash
python -m mgtg.demo --model open --pause       # HumanEval_126, seed 2: a test misses its mutant, the repair kills it
python -m mgtg.demo --model closed --pause     # HumanEval_134, seed 1: two targeted tests kill their mutants
```

`--pause` waits for Enter between steps. Choose another cell with `--cut`, `--method` (M1 or M2) and `--seed`, for example
`python -m mgtg.demo --cut HumanEval_43 --method M2 --model open --seed 3` (all mutants die at the first call, so it has
no targeting phase). If an answer is not in the cache, the demo stops with exit code 3 and calls no model.

The demo needs `workspaces/` (stage 1) and `results/cache/`. Both are git-ignored, so on a fresh clone the cache must be
copied from the machine that ran the experiment. Output goes to a new temporary directory, never to `results/`.

## Where the results are

**Start with [`results/analysis/m7_summary.md`](results/analysis/m7_summary.md)**: mutation scores, coverage, validity,
statistical tests, possibly equivalent mutants and cost of the main experiment.

| Path | Contents |
|---|---|
| `results/analysis/` | The M7 summary, its data (`m7_results.json`, `per_cut.csv`, `equivalent.csv`) and the figures |
| `results/experiment/<run>/posthoc.csv`, `posthoc/` | Re-evaluated final MS (D35) and MS after each call (D30) |
| `results/experiment/<run>/cells.csv` | One row per cell (method, model, seed, function): MS, coverage, validity, calls, tokens, cost |
| `results/experiment/<run>/cells/*.json` | Full record of each cell, including every generated test's outcome |
| `results/experiment/<run>/manifest.json` | Versions, configuration, prompts and hardware of each invocation |
| `results/experiment/<run>/spend.jsonl` | Every paid request with its cost |
| `results/m5_pilot_*/` | Pilots on the three development functions, reported separately |
| `results/runs/<run_id>/` | Raw prompts, answers and validation logs (git-ignored) |
| `results/self_quality/` | Coverage and mutation testing of this project's own code |

## Quality of our own code

```bash
pytest                                                       # unit tests; no network, no paid calls, no Ollama
pytest --cov --cov-branch                                    # line + branch coverage
python tests/self_quality/self_mutation.py run --work <empty dir>   # mutmut on the core modules
```

`bash tests/self_quality/coverage_report.sh` saves `results/self_quality/coverage.txt` and `coverage.xml` (and `html/`,
not committed). `self_mutation.py report --after <dir>/after` then
writes `results/self_quality/self_mutation.md`.

Mutation scores of the core modules (2026-12-26, from that file):

| Module | Mutants | Killed | MS |
|---|---|---|---|
| `validate/ast_filter.py` | 251 | 243 | 96.8% |
| `mutation/score.py` | 44 | 44 | 100.0% |
| `llm/dto.py` | 72 | 66 | 91.7% |
| `generators/common.py` (9 budget and accounting functions) | 563 | 558 | 99.1% |
| **Total** | 930 | 911 | 98.0% |

## Repository layout

| Path | Contents |
|---|---|
| `config.yaml` | Budget, seeds, models, prices, timeouts, status mapping, allowlist |
| `src/mgtg/` | `subjects/`, `mutation/`, `llm/`, `validate/`, `generators/`, `experiment/`, `analysis/` |
| `tests/` | Unit tests of our own code; `tests/self_quality/` runs mutmut on them |
| `data/` | HumanEval dataset |
| `workspaces/` | Generated directories per function (git-ignored) |

Generated tests are untrusted code. They pass a static filter and run in a subprocess with limits, but the sandbox has
known gaps: see `docs/SDD.md`, section 6.4.
