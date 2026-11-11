# Mutation-Guided LLM Unit Test Generation

COM4541 AI-Assisted Software Engineering, Ankara University — Project #27.

The project compares three ways of writing pytest unit tests for Python code: human-written tests (M0), an
LLM that sees only the code (M1), and an LLM that is repeatedly shown the mutants its tests failed to kill
(M2). Mutation score (mutmut) is the main metric. The method is in `docs/Midterm_Report.pdf`. Decisions that
differ from the report are listed in `docs/STATUS.md`.

## Setup (macOS / Linux)

Requires **Python 3.11** and [Ollama](https://ollama.com).

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt        # direct deps, pinned
# or, for the exact environment used in the experiments:
pip install -r requirements.lock
pip install --no-deps -e .              # makes `python -m mgtg...` work without PYTHONPATH

cp .env.example .env                   # only needed for the closed (paid) model; never commit .env

ollama serve &                         # if Ollama is not already running
ollama pull qwen2.5-coder:7b
```

## Running the tests of this project

```bash
pytest                    # unit tests of our own code
pytest --cov              # with line + branch coverage
```

## Building the HumanEval subjects (milestone M1)

```bash
python -m mgtg.subjects.humaneval        # builds workspaces/humaneval/HumanEval_<N>/ for all 164 problems,
                                         # runs the M0 tests on each canonical solution in the sandbox and
                                         # writes results/m1_workspaces.json
```

The dataset is committed at `data/humaneval/HumanEval.jsonl.gz` (MIT license, OpenAI). Its SHA-256 is checked
against `config.yaml` before use. If the file is missing, it is downloaded again from the URL in the config.

## Mutation runner pilot (milestone M2)

```bash
python -m mgtg.mutation.pilot --n 5      # mutmut on HumanEval_0..4 with M0 tests
                                         # -> results/m2_pilot.json, results/mutation_tool.json
```

## LLM layer smoke test (milestone M3)

```bash
python -m mgtg.llm.smoke --provider ollama --task HumanEval/0      # local, free
python -m mgtg.llm.smoke --provider anthropic --i-approve-paid-call # paid; needs ANTHROPIC_API_KEY in .env
```

Every call is logged to `results/runs/<run_id>/llm_calls.jsonl`.

## Repository layout

| Path | Contents |
|---|---|
| `config.yaml` | budget (B, k, r), temperature, seeds, models, timeouts, mutation status mapping, AST allowlist |
| `src/mgtg/` | `subjects/`, `mutation/`, `llm/`, `validate/`, `generators/`, `experiment/`, `analysis/` |
| `tests/` | unit tests for our own code |
| `data/` | HumanEval dataset (checksummed) |
| `docs/` | midterm report, milestone prompts, STATUS, SRS, SDD |
| `workspaces/` | generated per-CUT directories (git-ignored) |
| `results/` | `runs/` (raw JSONL logs, git-ignored), `tables/`, `figures/` |

## Status

See `docs/STATUS.md` for finished milestones and open items.
