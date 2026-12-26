# Software Requirements Specification (SRS)

Mutation-Guided LLM Unit Test Generation (`mgtg`), COM4541 Project #27. Structured in the spirit of IEEE 830.
Version of 2026-12-26 (milestone M8). Design: `docs/SDD.md`. Decisions D1-D40: `docs/STATUS.md`.

## 1. Introduction

### 1.1 Purpose
This document states what the system must do and under which constraints. Its readers are the project author, the
course jury, and anyone who wants to repeat the experiment. Every requirement has an identifier and is linked to the
tests that check it (section 4).

### 1.2 Scope
`mgtg` generates pytest unit tests for Python functions with a large language model (LLM) and measures how good they
are with mutation testing. It compares three sources of tests on the same code under test:

- **M0**: the human-written HumanEval checks, converted to pytest;
- **M1**: an LLM that sees only the code;
- **M2**: an LLM that is also shown the mutants which the current tests did not kill.

In scope: preparing the subjects, mutation analysis, test generation with one open and one closed model, validation
and repair of generated tests, the experiment runner, logging, metrics and post-hoc evaluation.

Out of scope (D38, future work): real-world modules (RQ4) and the Pynguin baseline (M3). The system does not fix bugs
in the code under test and does not judge whether that code is correct: the given code is the reference.

### 1.3 Definitions, Acronyms and Abbreviations

| Term | Meaning |
|---|---|
| CUT | Code under test: one function in a `solution.py` |
| Mutant | A copy of the CUT with one small change, made by mutmut |
| Killed / survived | At least one test fails on the mutant / every test passes on it |
| MS | Mutation score, K / (M - E): killed mutants over all mutants minus possibly equivalent ones |
| E | Possibly equivalent: mutants that survive every suite of every method (D8), computed only at analysis time |
| B, k, r | LLM calls per CUT; survivors targeted per round; repairs per test (`budget` in `config.yaml`) |
| Survivor / target | A mutant alive in the current round / the survivor one kill call is aimed at |
| Missed target | A test that passes on the original but does not kill its target; kept (D3) |
| Repair / format repair | A new request after a test failed validation / after an answer did not match the schema |
| Cell | One combination of method, model, seed and CUT |
| DTO | Data transfer object: a Pydantic model for an LLM answer |
| S65, S64, S20 | Subject sets fixed in D34 and D36 |
| Ledger | Append-only file with every paid request and its cost |

### 1.4 References
- Midterm report: `docs/Midterm_Report.pdf` (method and research questions).
- Decisions and deviations: `docs/STATUS.md`; fixed rules: `CLAUDE.md`.
- HumanEval dataset (OpenAI, MIT license): `data/humaneval/HumanEval.jsonl.gz`.
- IEEE Std 830-1998, Recommended Practice for Software Requirements Specifications.

### 1.5 Overview
Section 2 describes the product and its context. Section 3 lists the requirements. Section 4 maps them to tests.

## 2. Overall Description

### 2.1 Product Perspective
A local command-line system. It depends on mutmut (mutants), pytest (test execution), coverage.py (coverage), an Ollama
server on the same machine (open model) and the Anthropic API (closed model). It has no server part and no
database: all state is in files.

### 2.2 Product Functions
1. Build one workspace per HumanEval problem and verify its human-written tests.
2. Run mutation analysis on a test suite.
3. Generate tests with M1 or M2 under a fixed call budget.
4. Validate each generated test and repair it at most r times.
5. Run the whole experiment, resume it after a stop, and record metrics.
6. Re-evaluate final suites and compute the MS-vs-calls curve after a run.

### 2.3 User Characteristics
The user is a researcher or student who knows Python, pytest and the command line. For the closed model the user also
needs an API key and must approve each paid run.

### 2.4 Constraints
- Python 3.11 only (D13); mutmut 3.8.1 (D14); every dependency pinned with `==`.
- macOS or Linux: the sandbox uses POSIX process groups and resource limits.
- One machine runs everything. The machine used for the experiments is recorded in each `manifest.json`.
- The closed-model budget is limited to the caps in `config.yaml` (`spending`).

### 2.5 Assumptions and Dependencies
- The given `solution.py` is correct; a test that fails on it is wrong.
- Ollama serves the model named in `config.yaml`, and the model fits in memory.
- mutmut gives the same mutant ids and diffs for the same source (checked in M2, `results/m2_pilot.json`).

## 3. Specific Requirements

### 3.1 External Interface Requirements

#### 3.1.1 User Interfaces
Command-line modules (`python -m mgtg...`, listed in `README.md`). Exit codes of the experiment runner: 0 finished,
2 no API key, 3 paid run not approved, 4 spend cap reached, 5 pre-flight or argument check failed.

#### 3.1.2 Software Interfaces

| Interface | Use |
|---|---|
| mutmut 3.8.1 | `python -m mutmut run` in a temporary project; results from its `.meta` file |
| pytest | Subprocess, JUnit XML report, one result per test |
| coverage.py via pytest-cov | JSON report of `solution.py` |
| Ollama | HTTP `POST /api/chat` with a JSON schema in `format`; `/api/show`, `/api/tags` |
| Anthropic Messages API | Official SDK with a JSON-schema output format |

### 3.2 Functional Requirements

#### 3.2.1 Subject Preparation
- **FR-1** The system shall load HumanEval only if the file's SHA-256 equals the value in `config.yaml`.
- **FR-2** The system shall convert each `check()` function to pytest tests, one test per assert where the check
  contains only asserts, else one wrapping test.
- **FR-3** The system shall seed `random` in converted tests whose check uses it unseeded (D15).
- **FR-4** The system shall run the converted tests on the canonical solution and report every failure.
- **FR-5** The system shall fix the subject sets once, by rule and seed, and refuse to change them later (D34).

#### 3.2.2 Mutation Analysis
- **FR-6** The system shall run every mutation analysis in a fresh temporary copy (D14).
- **FR-7** The system shall map each mutmut status to killed or survived by the table in `config.yaml` (D7) and
  refuse an unmapped status.
- **FR-8** The system shall compute MS = K / (M - E), report it as undefined if M - E = 0, and refuse an E that
  contains a killed or unknown mutant.
- **FR-9** The system shall run a test against one chosen mutant with mutmut's own mechanism.

#### 3.2.3 LLM Test Generation (M1, M2)
- **FR-10** The system shall give M1 and M2 the same budget B, and count every request, including repairs and format
  repairs, toward it (D1). B shall never be exceeded.
- **FR-11** M1 shall never see mutant information. M2 shall start with the same request as M1.
- **FR-12** M2 shall pick at most k survivors per round with a seeded random generator (D4) and target each mutant at
  most `max_targets_per_mutant` times (D18).
- **FR-13** M2 shall ask for one test per target and show the code, the mutant's diff and the current tests.
- **FR-14** When every survivor has been targeted, M2 shall spend the remaining calls on M1-style requests and record
  the MS at the end of targeting (D27).
- **FR-15** The system shall accept only answers that match the DTO schema. An answer that does not match gets at most
  one format repair, and none if it was cut off (D24) or refused (D32).
- **FR-16** The output cap shall depend on the purpose of the call and be equal for both models (D25, D29, D31).
- **FR-17** Each request shall get its own reproducible seed (D22).

#### 3.2.4 Test Validation and Repair
- **FR-18** The system shall reject a test statically, without running it, if it does not parse, breaks an allowlist
  rule, or is not exactly one test function (D11).
- **FR-19** The system shall accept a test only if it passes on the original code. For M2 it shall also check whether
  the test fails on its target.
- **FR-20** The system shall send the rejection reason back to the model and retry at most r times (D2). After a
  missed target, the feedback shall name the calls that did not distinguish the mutant (D26).
- **FR-21** The system shall keep a test that misses its target and log it as such (D3), and drop invalid tests one by
  one.

#### 3.2.5 Experiment Execution and Logging
- **FR-22** The runner shall execute every planned cell once, skip finished cells, and resume an interrupted run with
  the same command.
- **FR-23** The runner shall refuse a second runner on the same output directory.
- **FR-24** The system shall log every prompt, raw answer, parsed DTO, validation result and token count as JSONL.
- **FR-25** Each invocation shall record code version, configuration hash, package and model versions, prompt hashes
  and hardware in `manifest.json`.
- **FR-26** The system shall record per cell: final MS, line and branch coverage, validity before and after repair,
  flakiness, calls, tokens, time and, for the closed model, cost.

#### 3.2.6 Analysis and Reporting
- **FR-27** The system shall rebuild the suite after every budget unit and compute the MS-vs-calls curve and its area
  without changing the run (D30).
- **FR-28** The system shall re-evaluate every final suite and list every difference from the stored result (D35).
- **FR-29** The system shall test RQ1 and RQ3 with the pre-registered statistics (D37). Results:
  `results/analysis/m7_summary.md`.

### 3.3 Performance Requirements
- **NFR-1** One pytest run, one mutmut run and one LLM request shall each stop at the limit set in `config.yaml`
  (`timeouts_s`).
- **NFR-2** A request that was already answered shall be replayed from the cache without a new request.
- **NFR-3** Metrics shall separate live time from replayed time.

### 3.4 Design Constraints
- **NFR-4** All experiment values shall come from `config.yaml`. The loader shall reject unknown keys and invalid
  values.
- **NFR-5** Prompts shall be versioned files whose SHA-256 is logged with every call.

### 3.5 Software System Attributes

#### 3.5.1 Security
- **NFR-6** Generated code shall never run inside the main process. It runs only in a subprocess on a temporary copy,
  with wall-clock, CPU and file-size limits for validation runs and a wall-clock limit for mutmut runs.
- **NFR-7** The subprocess environment shall contain no API key and no proxy setting.
- **NFR-8** Prompts shall mark code, tests, diffs and tool output as data and tell the model not to follow
  instructions inside them.
- **NFR-9** API keys shall be read only from the environment or `.env`, and never be printed or logged.

Known gaps are listed in `docs/SDD.md`, section 6.4.

#### 3.5.2 Cost
- **NFR-10** A paid run shall not start without the flag `--i-approve-paid-call`; without it the runner prints the
  estimate and stops.
- **NFR-11** Before each paid request the system shall check that logged spend plus the request's worst case stays
  within the cap, and shall write the request to the ledger before sending it. Unfinished requests count at their worst
  case.

#### 3.5.3 Reliability and Reproducibility
- **NFR-12** An interrupted cell shall never count as finished, and its partial files shall be moved aside, not
  deleted.
- **NFR-13** The same seed shall give the same survivor picks, request seeds and subject sample.

#### 3.5.4 Maintainability
- **NFR-14** Line and branch coverage of `src/mgtg` shall be at least 80%. The measured value is in
  `results/self_quality/coverage.txt`; mutation scores of the core modules are in
  `results/self_quality/self_mutation.md`.

### 3.6 Other Requirements
- **NFR-15** Every number in a table, figure or document shall come from a file the code wrote under `results/`.
  Checked by review, not by a test.

## 4. Requirements Traceability

`tests/` is omitted from the paths. Several tests often check one requirement; the table names the most direct ones.

| Requirement | Test file | Tests |
|---|---|---|
| FR-1 | `test_humaneval.py` | `test_ensure_dataset_accepts_matching_checksum`, `test_ensure_dataset_rejects_wrong_checksum` |
| FR-2 | `test_humaneval.py` | `test_all_assert_check_is_split_one_test_per_assert`, `test_check_with_loops_is_wrapped_into_single_test` |
| FR-3 | `test_humaneval.py` | `test_every_unseeded_humaneval_check_gets_seeded`, `test_seeded_conversion_draws_identical_inputs_across_runs` |
| FR-4 | `test_humaneval.py` | `test_verify_passes_for_correct_solution`, `test_verify_reports_failures_for_wrong_solution` |
| FR-5 | `test_experiment_selection.py` | `test_committed_selection_matches_the_config_and_census`, `test_main_writes_once_and_refuses_to_change` |
| FR-6 | `test_mutation_runner.py` | `test_fresh_dir_per_evaluation_sees_new_tests`, `test_original_workspace_untouched` |
| FR-7 | `test_score_and_toolinfo.py`, `test_config.py` | `test_map_statuses_follows_d7`, `test_map_statuses_rejects_unknown_status`, `test_status_mapping_must_cover_every_mutmut_status` |
| FR-8 | `test_score_and_toolinfo.py` | `test_equivalents_are_removed_from_denominator`, `test_all_equivalent_gives_undefined_score`, `test_killed_mutant_marked_equivalent_is_rejected` |
| FR-9 | `test_mutation_runner.py` | `test_single_mutant_check_agrees_with_mutmut` |
| FR-10 | `test_generators.py`, `test_budget_accounting.py` | `test_m1_spends_exactly_B_and_repair_calls_count`, `test_format_repair_is_not_allowed_past_the_budget`, `test_format_repairs_are_limited_by_what_is_left_of_B` |
| FR-11 | `test_generators.py` | `test_m1_never_shows_mutants_to_the_model`, `test_m2_initial_phase_matches_m1_requests` |
| FR-12 | `test_generators.py` | `test_pick_survivors_is_seeded_and_respects_limits`, `test_m2_stops_targeting_when_every_survivor_was_targeted` |
| FR-13 | `test_generators.py`, `test_llm.py` | `test_m2_targets_survivors_and_kills_one`, `test_kill_prompt_contains_diff_and_current_tests` |
| FR-14 | `test_generators.py` | `test_d27_fallback_more_only_after_targeting_ends_and_spends_all_of_B`, `test_d27_targeting_end_ms_is_the_last_round_measurement` |
| FR-15 | `test_llm.py` | `test_dto_rejects_malformed`, `test_only_one_repair_is_allowed`, `test_d24_truncated_unparsable_answer_gets_no_format_repair_ollama`, `test_d32_refusal_is_logged_not_parsed_and_gets_no_format_repair` |
| FR-16 | `test_generators.py` | `test_d25_per_purpose_caps_reach_both_clients` |
| FR-17 | `test_generators.py`, `test_budget_accounting.py` | `test_each_call_gets_its_own_reproducible_seed`, `test_call_seed_formula_and_bounds` |
| FR-18 | `test_ast_filter.py`, `test_checks.py`, `test_core_mutants.py` | `test_malicious_tests_are_rejected_with_reason`, `test_malicious_test_is_blocked_before_execution`, `test_second_test_function_or_test_class_is_rejected_statically`, `test_each_rule_reports_its_exact_text_and_line` |
| FR-19 | `test_checks.py` | `test_passes_on_original_rejects_wrong_expectation_with_reason`, `test_fails_on_targeted_mutant`, `test_equivalent_mutant_is_not_killed_and_reason_says_so` |
| FR-20 | `test_generators.py`, `test_budget_accounting.py` | `test_rejected_test_is_dropped_with_reason_after_r_repairs`, `test_d26_missed_target_repair_carries_the_calls_and_a_repair_is_still_made`, `test_failed_test_is_repaired_with_the_error_and_the_repair_is_kept` |
| FR-21 | `test_generators.py`, `test_budget_accounting.py` | `test_m2_keeps_test_that_misses_its_target_d3`, `test_missed_target_is_dropped_when_d3_is_switched_off` |
| FR-22 | `test_experiment_runner.py` | `test_plan_cells_orders_seed_cut_method_and_runs_m0_once`, `test_run_experiment_end_to_end_resume_and_csv` |
| FR-23 | `test_generators.py` | `test_second_pilot_on_the_same_out_is_refused_while_one_runs` |
| FR-24 | `test_llm.py`, `test_budget_accounting.py` | `test_valid_first_answer_uses_one_call_and_is_logged`, `test_unparsed_call_is_recorded_as_a_rejected_test` |
| FR-25 | `test_experiment_runner.py` | `test_main_open_run_writes_manifest_cells_and_csv`, `test_manifest_entry_closed_records_sdk_api_version_and_cap` |
| FR-26 | `test_experiment_runner.py`, `test_budget_accounting.py` | `test_llm_metrics_counts_refusals_truncations_cost_and_per_killed`, `test_flakiness_separates_flaky_from_always_failing`, `test_coverage_measure_real_sandbox_run`, `test_cell_summary_reports_every_count` |
| FR-27 | `test_experiment_runner.py` | `test_ms_curve_rebuilds_per_call_suites_and_carries_forward`, `test_format_repair_uses_its_own_budget_unit` |
| FR-28 | `test_experiment_runner.py` | `test_final_check_reports_mismatch_outcome_changes_and_missing_result`, `test_posthoc_covers_m0_excludes_cuts_and_lists_mismatches` |
| FR-29 | `test_m7.py` | `test_paired_test_agrees_with_scipy_and_is_antisymmetric`, `test_holm_is_monotone_capped_and_keeps_order`, `test_bootstrap_is_reproducible_and_follows_the_seed`, `test_families_and_direction` |
| NFR-1 | `test_sandbox.py`, `test_mutation_runner.py`, `test_generators.py` | `test_infinite_loop_is_killed_by_timeout`, `test_timeout_kills_mutmut`, `test_timeout_counts_as_one_call_without_format_repair` |
| NFR-2 | `test_llm.py` | `test_cache_replays_without_calling_provider`, `test_cache_key_depends_on_seed_and_messages` |
| NFR-3 | `test_generators.py` | `test_cache_hits_count_at_their_logged_latency_and_as_calls` |
| NFR-4 | `test_config.py` | `test_unknown_key_is_rejected`, `test_non_positive_budget_is_rejected` |
| NFR-5 | `test_llm.py` | `test_prompt_files_are_versioned`, `test_missing_placeholder_raises` |
| NFR-6 | `test_checks.py`, `test_sandbox.py` | `test_file_size_limit_stops_large_writes`, `test_cpu_limit_is_applied`, `test_original_workspace_is_not_modified` |
| NFR-7 | `test_sandbox.py` | `test_child_does_not_see_secret_env_vars`, `test_build_env_is_minimal` |
| NFR-8 | `test_llm.py` | `test_task_prompts_render_with_injection_guard` |
| NFR-9 | `test_llm.py`, `test_experiment_runner.py` | `test_anthropic_request_has_no_temperature_and_separates_system` (checks that the key is not in the log), `test_main_closed_needs_key_then_approval_and_prints_estimate` |
| NFR-10 | `test_spend.py`, `test_llm.py` | `test_paid_pilot_without_approval_prints_the_estimate_and_sends_nothing`, `test_smoke_refuses_paid_call_without_approval` |
| NFR-11 | `test_spend.py` | `test_cap_refuses_before_sending_and_logs_the_refusal`, `test_pending_is_written_before_the_request_and_completed_after`, `test_interrupted_and_failed_requests_count_at_their_worst_case` |
| NFR-12 | `test_generators.py` | `test_interrupted_cell_restarts_cleanly_with_the_same_command`, `test_interrupted_cell_write_is_not_taken_as_finished` |
| NFR-13 | `test_generators.py`, `test_experiment_selection.py` | `test_pick_survivors_is_seeded_and_respects_limits`, `test_build_selection_applies_rule_dev_exclusion_and_seeded_sample` |
| NFR-14 | whole suite | `results/self_quality/` |
| NFR-15 | none | Review |
