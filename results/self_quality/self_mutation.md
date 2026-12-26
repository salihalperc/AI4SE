# Mutation testing of our own core modules (mutmut 3.8.1)

Written by `tests/self_quality/self_mutation.py report`. MS = killed / mutants run (D7 mapping; no
mutant is removed as equivalent). Survivor diffs: `self_mutation.json`.

| Module | Scope | Mutants after | Killed after | MS after |
|---|---|---|---|---|
| `src/mgtg/validate/ast_filter.py` | whole module | 251 | 243 | 96.8% |
| `src/mgtg/mutation/score.py` | whole module | 44 | 44 | 100.0% |
| `src/mgtg/llm/dto.py` | whole module | 72 | 66 | 91.7% |
| `src/mgtg/generators/common.py` | 9 budget/accounting functions | 563 | 558 | 99.1% |
| **Total** | | 930 | 911 | 98.0% |
