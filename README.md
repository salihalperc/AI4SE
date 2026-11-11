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

cp .env.example .env                   # only needed for the closed (paid) model; never commit .env

ollama serve &                         # if Ollama is not already running
ollama pull qwen2.5-coder:7b
```

## Running the tests of this project

```bash
pytest                    # unit tests of our own code
pytest --cov              # with line + branch coverage
```

## Repository layout

| Path | Contents |
|---|---|
| `config.yaml` | budget (B, k, r), temperature, seeds, models, timeouts, mutation status mapping, AST allowlist |
| `src/mgtg/` | `subjects/`, `mutation/`, `llm/`, `validate/`, `generators/`, `experiment/`, `analysis/` |
| `tests/` | unit tests for our own code |
| `docs/` | midterm report, milestone prompts, STATUS, SRS, SDD |
| `workspaces/` | generated per-CUT directories (git-ignored) |
| `results/` | `runs/` (raw JSONL logs, git-ignored), `tables/`, `figures/` |

## Status

See `docs/STATUS.md` for finished milestones and open items.
