# Software Design Description (SDD)

Mutation-Guided LLM Unit Test Generation (`mgtg`). Structured in the spirit of IEEE 1016.
Version of 2026-12-26 (milestone M8). Requirements: `docs/SRS.md`. Decisions D1-D40: `docs/STATUS.md`.

## 1. Introduction

### 1.1 Purpose
This document explains how the system is built and why: its components, the M2 loop, the data it writes, and its
security design.

### 1.2 Scope
It covers the code under `src/mgtg/`, including the replay demo (4.9).

### 1.3 Definitions and References
Terms are defined in `docs/SRS.md`, section 1.3. The method comes from `docs/Midterm_Report.pdf`; where the two differ,
the decisions in `docs/STATUS.md` hold.

## 2. System Overview

The system takes a Python function, asks an LLM for pytest tests, keeps the valid ones, and measures them with mutation
testing. M1 only sees the code. M2 also sees mutants that its tests did not kill, one per request. Both use the same
budget, prompt style, validation and repair, so the difference between them is the mutation feedback.

Three principles shape the design:

1. **One shared pipeline.** M1 and M2 differ only in which request they send next. Budget, validation, repair and logging
   are the same code (`generators/common.py`).
2. **Files as the only state.** Each cell writes its result once, atomically. A stopped run resumes with the same
   command.
3. **Generated code is untrusted.** It passes a static filter first and then runs only in a subprocess.

## 3. Architectural Design

### 3.1 Component Diagram

```mermaid
flowchart LR
    CFG["config.yaml<br/>config.py"]
    subgraph SUB[subjects]
        HE["humaneval.py<br/>dataset, check() to pytest"]
    end
    subgraph EXP[experiment]
        SEL["selection.py<br/>subject sets"]
        RUN["runner.py<br/>cells, resume, manifest"]
        MET["metrics.py<br/>coverage_tool.py"]
        POST["posthoc.py<br/>re-evaluation, MS vs calls"]
    end
    subgraph GEN[generators]
        PIL["pilot.py<br/>tracked cell, lock, attempts"]
        M1["m1_baseline.py"]
        M2["m2_mutation_guided.py"]
        COM["common.py<br/>budget, validate + repair, summary"]
    end
    subgraph LLM[llm]
        BASE["base.py<br/>structured output, cache, log"]
        DTO["dto.py"]
        PRO["prompts/*.md"]
        OLL["ollama_client.py"]
        ANT["anthropic_client.py"]
        SPE["spend.py<br/>ledger and cap"]
    end
    subgraph VAL[validate]
        AST["ast_filter.py"]
        CHK["checks.py"]
        SBX["sandbox.py"]
    end
    subgraph MUT[mutation]
        MR["runner.py<br/>mutmut wrapper"]
        SC["score.py"]
    end
    ANA["analysis<br/>pilot reports; m7.py: statistics"]
    WS[("workspaces/")]
    RES[("results/")]
    OS["Ollama server<br/>(local)"]
    API["Anthropic API<br/>(paid)"]

    CFG --> RUN
    HE --> WS
    SEL --> RUN
    RUN --> PIL
    RUN --> MET
    PIL --> M1
    PIL --> M2
    M2 --> M1
    M1 --> COM
    M2 --> COM
    COM --> BASE
    COM --> CHK
    COM --> MR
    COM --> SC
    BASE --> DTO
    BASE --> PRO
    BASE --- OLL
    BASE --- ANT
    OLL --> OS
    ANT --> SPE
    ANT --> API
    CHK --> AST
    CHK --> SBX
    CHK --> MR
    MR --> SBX
    MR --> WS
    RUN --> RES
    POST --> MR
    POST --> RES
    ANA --> RES
```

### 3.2 Module Decomposition

| Package | Responsibility | Main entry points |
|---|---|---|
| `subjects` | HumanEval download check, conversion, workspaces. `realworld.py` is only an interface (D38) | `python -m mgtg.subjects.humaneval` |
| `mutation` | Run mutmut in a fresh copy, run tests on one mutant, compute MS, census | `run_mutmut`, `run_tests_on_mutant`, `mutation_score` |
| `llm` | Provider-independent client, schemas, prompts, response cache, spend ledger | `LLMClient.generate`, `make_client` |
| `validate` | Static filter, checks on the original and on a mutant, sandbox | `check_code`, `passes_on_original`, `fails_on_mutant`, `run_pytest` |
| `generators` | M1, M2, their shared pipeline, tracked execution of a cell | `run_m1`, `run_m2`, `run_tracked_gen_cell` |
| `experiment` | Subject selection, main runner, metrics, post-hoc evaluation | `python -m mgtg.experiment.runner`, `...posthoc` |
| `demo.py` | Offline replay of one cell (D38) | `python -m mgtg.demo` |
| `analysis` | Statistics, tables and figures of the main experiment (M7); reports on the pilots | `python -m mgtg.analysis.m7`, `...pilot_analysis` |

## 4. Detailed Design

### 4.1 Mutation-Guided Loop (M2)

Every LLM call counts toward B, including repairs and format repairs (D1).

```mermaid
flowchart TD
    A[CUT: solution.py] --> B["Initial suite, same request as M1<br/>1 call + repairs"]
    B --> C["Round: run mutmut on the current suite<br/>(fresh copy)"]
    C --> S{"Any survivors?"}
    S -- "no" --> E1["Stop: no_survivors<br/>rest of B is not used"]
    S -- "yes" --> T{"Any survivor<br/>not targeted yet? (D18)"}
    T -- "no" --> E2["Record MS at end of targeting (D27)"]
    E2 --> FB["Fallback: M1-style 'more' calls<br/>until B is used up (D27)"]
    T -- "yes" --> P["Pick up to k of them<br/>(seeded random, D4)"]
    P --> Q{"Next pick: killed by a test<br/>added in this round?"}
    Q -- "yes: skip, no call" --> N
    Q -- "no" --> F["Kill call: code + mutant diff + current tests,<br/>ask for ONE test"]
    F --> G{"Answer usable?"}
    G -- "cut off (D24) or refused (D32):<br/>log, no format repair" --> N
    G -- "schema error after<br/>one format repair" --> N
    G -- "yes" --> V["Validate: AST filter, passes on original,<br/>fails on target"]
    V --> H{Result}
    H -- "kills target" --> K["Keep: accepted"]
    H -- "invalid or missed target,<br/>repairs < r and calls left" --> R["Repair call with the reason;<br/>missed target: names the calls<br/>that gave the same result (D26)"]
    R -- "usable answer" --> V
    R -- "unusable answer" --> L
    H -- "no repair left" --> L{"Did a version pass<br/>on the original?"}
    L -- "yes" --> K2["Keep: accepted_missed_target (D3)"]
    L -- "no" --> X["Drop, log the reason"]
    K --> N{"More picks and<br/>calls left?"}
    K2 --> N
    X --> N
    N -- "more picks" --> Q
    N -- "picks done, calls left" --> C
    N -- "B used up" --> Z
    FB --> Z
    E1 --> Z["Final mutmut run, cell summary"]
```

Points that are easy to miss:
- A mutant is targeted at most once, plus r repairs. A kill call that was cut off or refused also uses up the target.
- If the initial call uses the whole budget, no round starts.
- If mutmut reports no mutants or fails, the loop stops with that reason.
- The random generator is seeded with the run seed and the CUT id, so the picks can be repeated.

### 4.2 One M2 Round (sequence)

See section 7.

### 4.3 M1 Baseline
M1 sends the initial request, then "more" requests that show the tests kept so far, until B is used up (D19). Each
request asks for `generation.tests_per_call` tests. No text about mutants appears in any M1 request.

### 4.4 Validation and Sandbox
`checks.py` runs these steps in order and stops at the first failure:

1. **Static:** the AST filter (section 6.2), then structure: exactly one test function with the announced name.
2. **On the original:** pytest in the sandbox; the named test must run and pass.
3. **On the target (M2 only):** the same file against the mutant. Failure or timeout means "killed" (D7).

A rejected test's reason text is the feedback for the repair request.

### 4.5 LLM Layer and DTO Schemas

`LLMClient.generate` sends messages with a JSON schema, validates the answer with Pydantic, sends at most one format
repair, and logs each attempt. The providers implement only `_complete`.

| DTO | Field | Constraint |
|---|---|---|
| `GeneratedTest` | `test_name` | matches `^test_[A-Za-z0-9_]{1,80}$` |
| | `test_code` | 1 to 8000 characters |
| | `target_behavior` | 1 to 500 characters |
| `TestSuiteResponse` | `tests` | 1 to 10 `GeneratedTest` |
| `KillMutantResponse` | `analysis` | 1 to 1500 characters; first field, so the model reasons before it writes the test |
| | `test` | one `GeneratedTest` |

All DTOs forbid unknown fields and are immutable. The repair prompt answers with `GeneratedTest`. The schema sent to
the providers (`wire_schema`) keeps only the structure, because constrained decoding does not support every keyword;
lengths and patterns are checked by Pydantic when the answer arrives.

| Prompt | Used for | Answer |
|---|---|---|
| `m1_suite_v4` | First request of M1 and M2 | `TestSuiteResponse` |
| `m1_more_v4` | M1 follow-ups, M2 fallback | `TestSuiteResponse` |
| `m2_kill_mutant_v4` | One surviving mutant | `KillMutantResponse` |
| `repair_v4` | A test that failed validation | `GeneratedTest` |
| `format_repair_v1` | An answer that did not match the schema | that of the repaired request |

The cache key covers provider, model, seed, messages, schema and options, including the output cap. A replayed answer counts as a call
and keeps its logged tokens and latency.

### 4.6 Mutation Runner
mutmut has no option for paths, so the runner writes a small project (solution, tests, `pyproject.toml`) to a temporary
directory, runs mutmut there and reads the statuses and diffs with mutmut's own functions. A new directory is used each
time because mutmut keeps stale results when only the tests change (D14). To test one mutant, the runner reuses
mutmut's transformed source and selects the variant with `MUTANT_UNDER_TEST`.

### 4.7 Experiment Runner and Metrics
The runner orders cells by seed, CUT and method. Before it writes anything it checks that Ollama has the model, or that
the API key is set and the paid run is approved. A cell file is written only when the cell is finished. Metrics are
computed per cell and flattened into `cells.csv`; E is not known at that point and is left to the analysis (D8).

`posthoc.py` runs later and changes no cell file. It rebuilds the suite after each budget unit, runs mutmut on every
distinct suite, and compares the final one with the stored result (D30, D35).

### 4.8 Analysis
`m7.py` reads the cell files and post-hoc files of both main runs and refuses an incomplete run. It computes E (D8) and
the method fixed in D37: paired Wilcoxon tests, effect sizes with bootstrap intervals and Holm correction. It writes the
tables and figures to `results/analysis/`; the results are in `results/analysis/m7_summary.md`. The other modules report on
the pilots.

### 4.9 Replay Demo
`demo.py` runs `run_m1` or `run_m2` on one cell again and prints each step. `DemoContext` extends `GenContext`: every
method calls the original one and only adds output. The client has the experiment's cache keys, but its cache is read-only
and its transport is removed, so a missing answer ends the demo instead of calling a model. The workspace is copied to a
temporary directory; `results/` and `workspaces/` are only read.

## 5. Data Design

### 5.1 Workspace Layout

```
workspaces/humaneval/HumanEval_<N>/
├── solution.py            the CUT
├── meta.json              task id, entry point, conversion mode
├── tests_m0/              converted human-written tests
└── gen/<run_id>/<label>/  one file per kept generated test
    gen/_interrupted/      partial suites of stopped attempts
```

### 5.2 Result and Log Formats

```
results/experiment/<run_name>/
├── cells/<cell>.json   summary, every test record, metrics       ├── manifest.json   one entry per invocation
├── cells.csv           one row per cell                          ├── spend.jsonl     ledger (closed model)
├── posthoc/, posthoc.csv   re-evaluation, MS vs calls            └── attempts.jsonl  started / finished lines
results/runs/<run_id>/<cell>/*.jsonl   raw logs (git-ignored)
results/cache/<open|closed>/           answers by request hash (git-ignored)
results/self_quality/                  coverage and mutation testing of our own code
```

| Log stream | One line per | Main fields |
|---|---|---|
| `llm_calls` | request | `messages`, `raw_output`, `parsed`, `parse_error`, tokens, `stop_reason`, `truncated`, `refused`, `cached`, `prompt_sha256`, `seed`, `context` |
| `validation` | validation of one version of a test | `status`, `reason`, `passes_original`, `kills_target` |
| `tests` | generated test, after repairs | `status`, `attempts`, `phase`, `target_mutant`, `final_name` |
| `rounds` | M2 round | `n_mutants`, `n_survivors`, `picks`, `skipped_already_killed` |
| `analysis` | parsed kill answer | the model's `analysis` text |
| `phases` | M2 cell | `targeting_end`, `fallback_calls`, `calls_per_phase` |
| `cells` | cell | the summary without test records |

Ledger events: `pending` before a request, `completed` or `failed` after it, `refused` if the cap blocked it.

## 6. Security Design

### 6.1 Threat Model

**What is protected:** the user's files and account, the API key, the money behind it, and the validity of the results.

**What is not trusted:** every LLM answer, and text inside the CUT, which may contain instructions. The model may be
wrong or manipulated; it is not assumed to be an attacker who studied this code.

| Threat | Example | Controls | What remains |
|---|---|---|---|
| Harmful generated code | A test deletes files or opens a connection | AST filter before any run; subprocess on a temporary copy; clean environment | Gaps 1-4 in section 6.4 |
| Resource exhaustion | Endless loop, huge file | Wall-clock limit on the process group; for validation runs also CPU and file-size limits | No memory limit (gap 1) |
| Prompt injection | A docstring says "ignore the rules" | Code, diffs, tests and errors are tagged as data, and the prompt says not to follow them; the answer must match a schema; the result is still filtered and executed as untrusted | The model may still obey. The damage is limited to a useless test or the gaps below |
| Secret leakage | A key in a log or in a test's environment | Key only in `.env` or the environment; the SDK reads it; child processes get a new environment | A test that gets past the filter could read `.env` from disk (gap 3) |
| Unplanned spending | A loop sends paid requests | Explicit approval flag, estimate first, hard cap on the worst case, ledger written before sending | None known within the cap; cost depends on correct prices in `config.yaml` |
| Tests that game the metric | A test always fails, so it "kills" every mutant | It must pass on the original first; flakiness is measured | None known |

### 6.2 AST Allowlist
The filter rejects what it cannot clearly allow. The lists are in `config.yaml` (`validation`).

| Rule | Rejects |
|---|---|
| `syntax` | code that does not parse |
| `import` | modules outside the allowlist, relative imports |
| `blocked_name` | `open`, `eval`, `exec`, `__import__` and others, also as aliases |
| `dunder_name`, `dunder_attribute`, `dunder_string` | access through `__names__`, also inside strings |
| `dynamic_attribute` | `getattr` and similar with a name computed at run time, or passed on as a value |
| `blocked_attribute`, `blocked_fixture` | file and process methods, modules exposed by allowed modules (D40); fixtures such as `tmp_path`, `monkeypatch` |
| `top_level` | statements that would run at import time |

### 6.3 Sandboxed Execution

| Measure | Validation runs (`sandbox.py`) | mutmut runs (`mutation/runner.py`) |
|---|---|---|
| Temporary copy, original untouched | yes | yes |
| Own process group, killed at the wall-clock limit | yes | yes |
| New environment without keys and proxies | yes | yes |
| CPU and file-size limits set by us | yes | no (mutmut sets its own CPU limit per mutant) |
| Memory limit | no | no |
| Network blocked by the operating system | no | no |

### 6.4 Known Gaps
1. **No memory limit.** A hanging mutant can allocate until the machine swaps. This happened with HumanEval_39, which was
   excluded for that reason (D36).
2. **No operating-system network sandbox.** Network modules are blocked only by the import allowlist.
3. **No file-system isolation.** The child process runs as the same user and could read or write by absolute path if the
   filter let such code through.
4. **The AST filter checks names, not values.** The bypass through module attributes (`typing.sys.modules['os']`) found
   in M8 was closed after the runs (D40): the names under which allowed modules expose other modules are blocked, and a
   test compares the list with the real modules. No saved generated test is affected
   (`results/self_quality/filter_d40_scan.json`). Other routes remain, for example strings that `typing.get_type_hints`
   evaluates or the helpers of the `pytest` module, and then gaps 2 and 3 apply.

Running the experiment in a container without network and with a memory limit would close gaps 1 to 3 and limit gap 4.
This is future work.

## 7. Sequence Diagrams

One M2 round for one target that needs a repair:

```mermaid
sequenceDiagram
    participant G as M2 loop
    participant C as GenContext (common.py)
    participant R as mutation/runner.py
    participant L as LLMClient
    participant P as Provider
    participant V as checks.py
    participant S as sandbox.py

    G->>C: mutmut()
    C->>R: run_mutmut(current suite)
    R-->>G: mutants, statuses, diffs, transformed source
    G->>G: pick up to k survivors not targeted yet
    G->>C: call(kill prompt: code, diff, tests)
    C->>C: check calls left, derive seed and output cap
    C->>L: generate(messages, KillMutantResponse)
    L->>P: request with JSON schema
    P-->>L: raw answer, tokens, stop reason
    L->>L: validate with Pydantic, log
    L-->>C: LLMResult
    C->>C: charge B
    C-->>G: parsed answer
    G->>C: process_test(test, target)
    C->>V: passes_on_original(test)
    V->>V: AST filter and structure
    V->>S: run_pytest(original)
    S-->>V: passed
    C->>V: fails_on_mutant(test, target)
    V->>R: run_tests_on_mutant
    R->>S: run_pytest(MUTANT_UNDER_TEST = target)
    S-->>V: passed, so the target is missed
    V-->>C: missed target
    C->>L: generate(repair prompt with the calls that did not help)
    L->>P: request
    P-->>L: corrected test
    L-->>C: LLMResult
    C->>C: charge B
    C->>V: both checks again
    V-->>C: fails on the target
    C->>C: write the test file, log the record
    C-->>G: TestRecord (accepted)
```

## 8. Traceability to Requirements

| Requirements (`docs/SRS.md`) | Design element |
|---|---|
| FR-1 to FR-4 | `subjects/humaneval.py` |
| FR-5 | `experiment/selection.py` |
| FR-6 to FR-9 | `mutation/runner.py`, `mutation/score.py` (4.6) |
| FR-10 to FR-14, FR-17 | `generators/` (4.1, 4.3) |
| FR-15, FR-16 | `llm/base.py`, `llm/dto.py` (4.5) |
| FR-18 to FR-21 | `validate/`, `generators/common.py` (4.4, 6.2) |
| FR-22 to FR-26 | `experiment/runner.py`, `experiment/metrics.py`, `generators/pilot.py` (4.7) |
| FR-27, FR-28 | `experiment/posthoc.py` (4.7) |
| FR-29 | `analysis/m7.py` (4.8) |
| NFR-1, NFR-6, NFR-7 | `validate/sandbox.py`, `mutation/runner.py` (6.3) |
| NFR-2, NFR-3, NFR-5, NFR-8, NFR-9 | `llm/` (4.5, 6.1) |
| NFR-4 | `config.py` |
| NFR-10, NFR-11 | `llm/spend.py`, `experiment/runner.py` (6.1) |
| NFR-12, NFR-13 | `generators/pilot.py`, `generators/m2_mutation_guided.py` |

## 9. Decision Log
Design decisions are not repeated here. `docs/STATUS.md` gives each decision (D1-D40) with its reason and date;
`CLAUDE.md` lists the rules that follow from them. The ones that shape this design most: D1 (budget), D2 (same validation
for both methods), D7 (status mapping), D11 (filter), D14 (fresh copies), D18 and D27 (when targeting ends), D24 and D32
(cut-off and refused answers), D26 (feedback after a missed target), D30 and D35 (post-hoc evaluation).
