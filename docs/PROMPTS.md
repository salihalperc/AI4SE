# Prompts for Claude Code (one milestone at a time)

How to use:
1. Create an empty folder (e.g. `ai4se/`), put `CLAUDE.md` in its root and this file at `docs/PROMPTS.md`.
   Copy the midterm PDF to `docs/Midterm_Report.pdf`.
2. Open the folder in VS Code, start Claude Code, paste **Prompt 0**, then each milestone prompt in order.
3. After each milestone, check the "Done when" line yourself before moving on.
4. If the context gets long, ask it to update `docs/STATUS.md`, then `/clear`, then continue with
   "Read CLAUDE.md and docs/STATUS.md, then do milestone Mx from docs/PROMPTS.md."

---

## Prompt 0 — Kick-off
```
Read CLAUDE.md and docs/Midterm_Report.pdf (Sections VIII and IX are the method and scope).
Do not write code yet. Reply with: (1) your understanding of M0/M1/M2 and the loop in 5-8 bullets,
(2) anything in the report that is ambiguous or that you think will not work in practice,
(3) which mutmut version you plan to use and how its CLI works, verified from its docs/--help.
Then wait.
```

## M0 — Project skeleton
```
Milestone M0. Create the layout from CLAUDE.md: pyproject.toml (Python 3.11), requirements.txt with
pinned versions (pytest, pytest-cov, coverage, mutmut, pydantic, pyyaml, requests, anthropic, ollama
client or plain HTTP, datasets or the human-eval jsonl, scipy, pandas, matplotlib), config.yaml
(B=10, k=3, r=2, temperature=0.0, seeds [1,2,3], model names, timeouts), .env.example, .gitignore,
README with setup steps (venv, `ollama pull qwen2.5-coder:7b`), docs/STATUS.md.
Also create docs/SRS.md and docs/SDD.md as skeletons (headings only, IEEE 830 style) with one Mermaid
diagram of the M2 loop in SDD.md.
Done when: `pip install -r requirements.txt` works, `pytest` runs (0 tests is fine), STATUS.md updated.
```

## M1 — Subjects (HumanEval workspaces)
```
Milestone M1. Implement src/mgtg/subjects/humaneval.py:
- Load HumanEval (164 problems). For each problem create workspaces/humaneval/<task_id>/ with
  `solution.py` (prompt + canonical_solution) and `tests_m0/test_reference.py` (convert check(candidate)
  into pytest that imports from solution.py).
- Verify every workspace: M0 tests pass on the canonical solution. Report how many pass; list failures
  with reasons instead of hiding them.
- Leave realworld.py as an interface with a TODO (modules chosen later).
- Unit tests in tests/ for the converter.
Done when: a script builds all 164 workspaces, the pass count is printed from a real run and saved to
results/m1_workspaces.json.
```

## M2 — Mutation runner
```
Milestone M2. Implement src/mgtg/mutation/runner.py and score.py:
- Given a workspace and a test directory, run mutmut on solution.py with that test suite (isolated per
  workspace, configurable timeout), and return per-mutant status (killed / survived / timeout / suspicious)
  plus the diff of each mutant.
- Function to run one specific test file against one specific mutant (needed to check "fails on targeted
  mutant"). Use mutmut's own mechanism if it has one; otherwise apply the mutant diff to a temp copy.
- score.py: MS = K / (M - E), with E given as a set of possibly-equivalent mutant ids.
- Record the mutmut version and the operator list in results/mutation_tool.json.
Pilot: run on 5 HumanEval workspaces with their M0 tests and save results/m2_pilot.json.
Done when: unit tests pass and the pilot file exists with real per-mutant results. Tell me the runtime per
workspace so we can estimate the full experiment.
```

## M3 — LLM layer
```
Milestone M3. Implement src/mgtg/llm/:
- base.py: LLMClient interface -> generate(messages, response_model) returning a parsed Pydantic object,
  plus usage (input/output tokens, latency).
- ollama_client.py (qwen2.5-coder:7b, local) and anthropic_client.py (model id from config; do NOT call it
  in this milestone except one tiny smoke call after asking me).
- dto.py: Pydantic models, e.g. GeneratedTest {test_name, test_code, target_behavior} and
  TestSuiteResponse {tests: list[GeneratedTest]}. Reject malformed output; one repair re-prompt allowed.
- prompts/: templates for (a) M1 suite generation, (b) M2 kill-this-mutant request (original code +
  mutant diff + current tests), (c) repair-after-error. Keep them in files, versioned.
- Every call logged to results/runs/<run_id>/llm_calls.jsonl (prompt, raw output, parsed, tokens, latency).
- Add a simple on-disk cache keyed by (model, prompt hash, seed) so reruns don't re-spend.
Done when: unit tests with a fake client pass, and one real Ollama call on one HumanEval task returns a
valid DTO (show the logged JSON line).
```

## M4 — Validation and safety
```
Milestone M4. Implement src/mgtg/validate/:
- ast_filter.py: reject tests that import os, subprocess, socket, shutil, pathlib write ops, requests,
  urllib, ctypes, importlib, or call open() in write/append mode, eval/exec/compile, __import__.
  Return a reason string. Unit-test with good and malicious examples.
- sandbox.py: run pytest on given test files in a subprocess, temp copy of the workspace, timeout,
  minimal env (no proxy/API key vars), capture result per test.
- checks.py: passes_on_original(test), fails_on_mutant(test, mutant_id), is_flaky(test, n=3).
Done when: unit tests cover all three modules, including a test that a malicious generated test is
blocked and a test that an infinite loop is killed by the timeout.
```

## M5 — Generators M1 and M2
```
Milestone M5. Implement generators/m1_baseline.py and generators/m2_mutation_guided.py following
CLAUDE.md exactly (same budget B for both; in M1 extra calls ask for additional tests without mutant
info). Every generated test goes through M4 validation; record per-test status (accepted / rejected +
reason / repaired after n tries). Output: final suite files in the workspace plus a JSON summary.
Pilot: run M1 and M2 with Ollama on 10 HumanEval tasks, seed 1. Save results/m5_pilot/.
Done when: the pilot runs end to end and you show me a table built from the saved files (not typed):
per task MS for M0, M1, M2, number of LLM calls, accepted/rejected tests.
```

## M6 — Experiment runner and metrics
```
Milestone M6. Implement experiment/runner.py, metrics.py, coverage_tool.py:
- Runs {methods} x {models} x {seeds} x {subjects} from config, resumable (skips finished cells).
- Metrics per cell: MS (with/without possibly-equivalent), line/branch coverage, validity rate,
  flakiness, LLM calls, tokens, wall-clock, cost per killed mutant (cost from a price table in config).
- Writes results/experiment/<name>/cells.csv and a manifest with versions, config hash, git commit.
Before any paid run: print the estimated calls/tokens/cost and wait for my approval.
Done when: a full HumanEval run with Ollama for seed 1 finishes (or a clear estimate of runtime if too
long, with a plan to split it).
```

## M7 — Analysis
```
Milestone M7. Implement analysis/: Wilcoxon signed-rank (paired per CUT) for M2 vs M1 and closed vs open,
effect size, mean ± std over seeds, the possibly-equivalent mutant set, and figures (MS per method box
plot, cost vs MS scatter, validity rates). Tables as CSV + LaTeX. Every number read from results files.
Done when: `python -m mgtg.analysis.report` regenerates all tables/figures from scratch.
```

## M8 — Quality of our own code + docs
```
Milestone M8. (1) Raise our own test coverage to >= 80% (pytest-cov report saved). (2) Run mutmut on our
core modules (validate/ and mutation/score.py) and report the mutation score of our own tests.
(3) Fill docs/SRS.md and docs/SDD.md (requirements, architecture, Mermaid component + sequence diagrams,
security design, DTO schemas). (4) Update README.
Done when: coverage and mutation reports exist under results/self_quality/ and docs are complete.
```

## M9 — Real-world modules, optional Pynguin, demo
```
Milestone M9. (1) Propose 5 real-world Python modules matching the criteria in the report (pure-ish,
100–500 LOC, existing tests, permissive license); wait for my approval before adding them.
(2) Optional: Pynguin on HumanEval (verify its CLI and Python version support first).
(3) A small Streamlit (or FastAPI + HTML) demo for the live defense: pick a function, run M1 and M2 live
with Ollama, show surviving mutants shrinking and the final MS. It must work offline.
Done when: demo runs locally with one command and real-world results are added to the experiment.
```
