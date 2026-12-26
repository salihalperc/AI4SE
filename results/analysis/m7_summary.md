# M7 — analysis of the main experiment

Written by `python -m mgtg.analysis.m7` from files below `results/` only. Do not edit: a new run overwrites it.

## 0. Data

| Model | LLM | Run | CUTs | Seeds | Excluded CUTs (D36) |
|---|---|---|---|---|---|
| closed | claude-haiku-5-5 | closed_main | 64 | 1, 2, 3 | HumanEval_39 |
| open | qwen2.5-coder:7b | open_main | 20 | 1, 2, 3 | none |

Cells of excluded CUTs kept on disk but used nowhere below, except in the ledger total (closed; reason in `docs/STATUS.md`, D36): HumanEval_39__M0, HumanEval_39__M1__closed__s1, HumanEval_39__M1__closed__s2, HumanEval_39__M2__closed__s1, HumanEval_39__M2__closed__s2.

All means, medians and IQRs are over CUTs; each CUT enters with its mean over the seeds. IQR = Q3 − Q1 (inclusive quantiles).

## 1. Methods

### Final mutation score (D30, re-evaluated per D35)

| Model | Method | MS | n CUTs | Mean | Median | Q1 | Q3 | IQR |
|---|---|---|---|---|---|---|---|---|
| closed | M0 | with E | 64 | 0.856 | 0.894 | 0.814 | 0.933 | 0.120 |
| closed | M0 | without E | 64 | 0.907 | 0.930 | 0.878 | 1.000 | 0.122 |
| closed | M1 | with E | 64 | 0.936 | 0.953 | 0.909 | 0.982 | 0.073 |
| closed | M1 | without E | 64 | 0.990 | 1.000 | 1.000 | 1.000 | 0.000 |
| closed | M2 | with E | 64 | 0.941 | 0.957 | 0.911 | 1.000 | 0.089 |
| closed | M2 | without E | 64 | 0.995 | 1.000 | 1.000 | 1.000 | 0.000 |
| open | M0 | with E | 20 | 0.861 | 0.894 | 0.833 | 0.921 | 0.088 |
| open | M0 | without E | 20 | 0.926 | 0.935 | 0.909 | 1.000 | 0.091 |
| open | M1 | with E | 20 | 0.874 | 0.892 | 0.831 | 0.949 | 0.118 |
| open | M1 | without E | 20 | 0.940 | 0.957 | 0.918 | 1.000 | 0.082 |
| open | M2 | with E | 20 | 0.858 | 0.874 | 0.772 | 0.949 | 0.177 |
| open | M2 | without E | 20 | 0.923 | 0.948 | 0.896 | 1.000 | 0.104 |

"With E" = K / M; "without E" = K / (M − E), D8. M0 does not depend on the model; its rows differ only by the CUT set. Comparisons with M0 are descriptive (D37).

Source of the final MS per cell:

| Model | Method | Re-evaluated | Stored (re-evaluation gave none) | Undefined (left out) |
|---|---|---|---|---|
| closed | M0 | 64 | 0 | 0 |
| closed | M1 | 192 | 0 | 0 |
| closed | M2 | 192 | 0 | 0 |
| open | M0 | 20 | 0 | 0 |
| open | M1 | 59 | 0 | 1 |
| open | M2 | 60 | 0 | 0 |

### Coverage of the final suites

| Model | Method | Coverage | n CUTs | Mean | Median | IQR |
|---|---|---|---|---|---|---|
| closed | M0 | line | 64 | 0.985 | 1.000 | 0.000 |
| closed | M0 | branch | 50 | 0.966 | 1.000 | 0.000 |
| closed | M1 | line | 64 | 0.998 | 1.000 | 0.000 |
| closed | M1 | branch | 50 | 0.996 | 1.000 | 0.000 |
| closed | M2 | line | 64 | 0.998 | 1.000 | 0.000 |
| closed | M2 | branch | 50 | 0.996 | 1.000 | 0.000 |
| open | M0 | line | 20 | 0.987 | 1.000 | 0.000 |
| open | M0 | branch | 15 | 0.965 | 1.000 | 0.000 |
| open | M1 | line | 20 | 0.996 | 1.000 | 0.000 |
| open | M1 | branch | 15 | 0.992 | 1.000 | 0.000 |
| open | M2 | line | 20 | 0.991 | 1.000 | 0.000 |
| open | M2 | branch | 15 | 0.977 | 1.000 | 0.000 |

CUTs without branches have no branch coverage and are left out of it.

### Budget use

| Model | Method | Cells | Calls used, total | Mean per CUT | Median | IQR | Early stops (no_survivors) | Stop reasons |
|---|---|---|---|---|---|---|---|---|
| closed | M1 | 192 | 2880 | 15.000 | 15.000 | 0.000 | 0 | budget_exhausted 192 |
| closed | M2 | 192 | 2120 | 11.042 | 15.000 | 10.750 | 64 | all_survivors_targeted 120, budget_exhausted 8, no_survivors 64 |
| open | M1 | 60 | 900 | 15.000 | 15.000 | 0.000 | 0 | budget_exhausted 60 |
| open | M2 | 60 | 805 | 13.417 | 15.000 | 0.000 | 7 | all_survivors_targeted 41, budget_exhausted 12, no_survivors 7 |

### Validity of generated tests (RQ2)

Denominator: test records. A request that yielded no usable answer is one record ("no answer").

| Model | Method | Records | First attempt: AST-rejected | failed on original | no answer | valid | Repaired | Repaired / invalid with a repair | Kept |
|---|---|---|---|---|---|---|---|---|---|
| closed | M1 | 10719 | 28/10719 (0.003) | 753/10719 (0.070) | 9/10719 (0.001) | 9929/10719 (0.926) | 599/10719 (0.056) | 599/713 (0.840) | 10528/10719 (0.982) |
| closed | M2 | 5542 | 15/5542 (0.003) | 345/5542 (0.062) | 22/5542 (0.004) | 5160/5542 (0.931) | 283/5542 (0.051) | 283/324 (0.873) | 5443/5542 (0.982) |
| open | M1 | 2120 | 5/2120 (0.002) | 535/2120 (0.252) | 3/2120 (0.001) | 1577/2120 (0.744) | 97/2120 (0.046) | 97/471 (0.206) | 1674/2120 (0.790) |
| open | M2 | 1275 | 6/1275 (0.005) | 330/1275 (0.259) | 1/1275 (0.001) | 938/1275 (0.736) | 84/1275 (0.066) | 84/289 (0.291) | 1022/1275 (0.802) |

Last status of the tests that were dropped:

| Model | Method | AST-rejected | Failed on original | No answer |
|---|---|---|---|---|
| closed | M1 | 5 | 177 | 9 |
| closed | M2 | 3 | 74 | 22 |
| open | M1 | 2 | 441 | 3 |
| open | M2 | 6 | 245 | 2 |

"Failed on original" covers every way of not passing on the original code (failure, error, timeout). Kept includes M2 tests that missed their target (D3).

### M2 kill attempts

One attempt = one targeted mutant (its repair included). Missed = passes on the original, kept, target survives.

| Model | Targets | Killed | Missed | Rejected | Success rate |
|---|---|---|---|---|---|
| closed | 511 | 238 | 252 | 21 | 0.466 |
| open | 199 | 11 | 143 | 45 | 0.055 |

## 2. Statistical tests (D37)

Two-sided paired Wilcoxon signed-rank test on per-CUT seed means, zero_method="pratt", alpha 0.05. r = matched-pairs rank-biserial correlation on the same Pratt ranks; 95% percentile bootstrap CI, 10000 resamples over CUTs, seed 20261222. A is the first-named side: r > 0 means A is higher. A CUT is dropped if either side is undefined. p-values: scipy's default method (exact for small samples without ties or zeros, else the normal approximation without continuity correction).

### RQ1 family (4 tests, Holm)

| Comparison | Metric | n used | Dropped | of these M−E=0 | Mean A | Mean B | Mean diff | Median diff | + / − / 0 | W | p | p (Holm) | p (Holm) < 0.05 | r | 95% CI of r |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| M2 vs M1, closed, S64 | final MS | 64 | 0 | 0 | 0.941 | 0.936 | 0.005 | 0.000 | 12 / 1 / 51 | 62.0 | 0.0026 | 0.0106 | yes | 0.836 | [0.470, 1.000] |
| M2 vs M1, open, S20 | final MS | 20 | 0 | 0 | 0.858 | 0.874 | -0.015 | 0.000 | 3 / 7 / 10 | 41.5 | 0.1486 | 0.2862 | no | -0.465 | [-1.000, 0.167] |
| M2 vs M1, closed, S64 | MS without E | 64 | 0 | 0 | 0.995 | 0.990 | 0.005 | 0.000 | 12 / 1 / 51 | 62.5 | 0.0027 | 0.0106 | yes | 0.834 | [0.466, 1.000] |
| M2 vs M1, open, S20 | MS without E | 20 | 0 | 0 | 0.923 | 0.940 | -0.017 | 0.000 | 3 / 7 / 10 | 41.0 | 0.1431 | 0.2862 | no | -0.471 | [-1.000, 0.154] |

### RQ3 family (2 tests, Holm)

| Comparison | Metric | n used | Dropped | of these M−E=0 | Mean A | Mean B | Mean diff | Median diff | + / − / 0 | W | p | p (Holm) | p (Holm) < 0.05 | r | 95% CI of r |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| closed vs open, M2, S20 | final MS | 20 | 0 | 0 | 0.929 | 0.858 | 0.070 | 0.049 | 13 / 0 / 7 | 0.0 | 4.95e-04 | 9.91e-04 | yes | 1.000 | [1.000, 1.000] |
| closed vs open, M1, S20 | final MS | 20 | 0 | 0 | 0.921 | 0.874 | 0.048 | 0.026 | 12 / 0 / 8 | 0.0 | 7.52e-04 | 9.91e-04 | yes | 1.000 | [1.000, 1.000] |

## 3. AUC of MS vs calls (D30, secondary)

AUC = mean of MS after calls 1..B; after an early stop the last value is carried forward.

| Model | Method | n CUTs | Mean | Median | IQR | Cells without AUC |
|---|---|---|---|---|---|---|
| closed | M1 | 64 | 0.923 | 0.941 | 0.068 | 0 |
| closed | M2 | 64 | 0.922 | 0.946 | 0.076 | 0 |
| open | M1 | 20 | 0.857 | 0.881 | 0.120 | 1 |
| open | M2 | 20 | 0.844 | 0.859 | 0.160 | 0 |

Outside both families: p-values are not adjusted.

| Comparison | Metric | n used | Dropped | of these M−E=0 | Mean A | Mean B | Mean diff | Median diff | + / − / 0 | W | p | r | 95% CI of r |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| M2 vs M1, closed, S64 | AUC | 64 | 0 | 0 | 0.922 | 0.923 | -0.000 | 0.000 | 18 / 23 / 23 | 841.0 | 0.6758 | -0.068 | [-0.388, 0.256] |
| M2 vs M1, open, S20 | AUC | 20 | 0 | 0 | 0.844 | 0.857 | -0.013 | -0.000 | 3 / 10 / 7 | 40.0 | 0.0509 | -0.560 | [-1.000, -0.046] |

Mean MS after each call:

| Calls | closed M1 | closed M2 | open M1 | open M2 |
|---|---|---|---|---|
| 1 | 0.851 | 0.851 | 0.811 | 0.811 |
| 2 | 0.899 | 0.886 | 0.830 | 0.818 |
| 3 | 0.911 | 0.903 | 0.835 | 0.822 |
| 4 | 0.919 | 0.915 | 0.853 | 0.837 |
| 5 | 0.924 | 0.920 | 0.853 | 0.842 |
| 6 | 0.929 | 0.926 | 0.855 | 0.845 |
| 7 | 0.930 | 0.930 | 0.861 | 0.848 |
| 8 | 0.933 | 0.933 | 0.867 | 0.849 |
| 9 | 0.934 | 0.935 | 0.867 | 0.850 |
| 10 | 0.934 | 0.937 | 0.868 | 0.854 |
| 11 | 0.934 | 0.938 | 0.868 | 0.857 |
| 12 | 0.935 | 0.940 | 0.869 | 0.857 |
| 13 | 0.935 | 0.941 | 0.871 | 0.857 |
| 14 | 0.935 | 0.941 | 0.872 | 0.857 |
| 15 | 0.936 | 0.941 | 0.874 | 0.858 |

## 4. Possibly equivalent mutants (E, D8)

Total E = 96 of 1630 mutants, in 40 of 64 CUTs. E is one set per CUT over all final suites of both models and M0. CUTs without open-model suites rest on fewer suites, so their E is more likely to contain killable mutants.

| CUT | Mutants | E | Final suites (closed run) | Final suites (open run) | Mutants in E |
|---|---|---|---|---|---|
| HumanEval_6 | 20 | 0 | 7 | 0 | — |
| HumanEval_10 | 15 | 0 | 7 | 7 | — |
| HumanEval_17 | 11 | 0 | 7 | 7 | — |
| HumanEval_18 | 11 | 1 | 7 | 0 | how_many_times#5 |
| HumanEval_19 | 40 | 1 | 7 | 0 | sort_numbers#31 |
| HumanEval_20 | 20 | 0 | 7 | 0 | — |
| HumanEval_25 | 20 | 2 | 7 | 0 | factorize#4, factorize#19 |
| HumanEval_31 | 15 | 0 | 7 | 0 | — |
| HumanEval_36 | 26 | 1 | 7 | 0 | fizz_buzz#15 |
| HumanEval_38 | 28 | 1 | 7 | 7 | encode_cyclic#15 |
| HumanEval_40 | 19 | 0 | 7 | 0 | — |
| HumanEval_43 | 12 | 0 | 7 | 7 | — |
| HumanEval_46 | 30 | 1 | 7 | 0 | fib4#21 |
| HumanEval_51 | 14 | 0 | 7 | 0 | — |
| HumanEval_59 | 34 | 2 | 7 | 0 | largest_prime_factor#3, largest_prime_factor#24 |
| HumanEval_68 | 18 | 0 | 7 | 7 | — |
| HumanEval_69 | 19 | 1 | 7 | 7 | search#6 |
| HumanEval_71 | 30 | 0 | 7 | 7 | — |
| HumanEval_72 | 17 | 1 | 7 | 0 | will_it_fly#8 |
| HumanEval_75 | 42 | 0 | 7 | 0 | — |
| HumanEval_78 | 20 | 1 | 7 | 0 | hex_key#14 |
| HumanEval_80 | 21 | 0 | 7 | 0 | — |
| HumanEval_81 | 64 | 0 | 7 | 0 | — |
| HumanEval_87 | 19 | 2 | 7 | 7 | get_row#10, get_row#13 |
| HumanEval_88 | 16 | 1 | 7 | 0 | sort_array#10 |
| HumanEval_89 | 18 | 1 | 7 | 7 | encrypt#12 |
| HumanEval_93 | 16 | 0 | 7 | 0 | — |
| HumanEval_94 | 31 | 1 | 7 | 7 | skjkasdkd#22 |
| HumanEval_95 | 45 | 6 | 7 | 7 | check_dict_case#9, check_dict_case#10, check_dict_case#11, check_dict_case#34, check_dict_case#35, check_dict_case#36 |
| HumanEval_98 | 16 | 0 | 7 | 0 | — |
| HumanEval_99 | 30 | 4 | 7 | 7 | closest_integer#18, closest_integer#24, closest_integer#29, closest_integer#30 |
| HumanEval_105 | 45 | 0 | 7 | 0 | — |
| HumanEval_106 | 38 | 2 | 7 | 0 | f#19, f#30 |
| HumanEval_108 | 18 | 4 | 7 | 7 | count_nums#2, count_nums#3, count_nums#4, count_nums#16 |
| HumanEval_109 | 18 | 1 | 7 | 0 | move_one_ball#6 |
| HumanEval_111 | 18 | 2 | 7 | 7 | histogram#9, histogram#14 |
| HumanEval_114 | 23 | 1 | 7 | 0 | minSubArraySum#8 |
| HumanEval_116 | 10 | 0 | 7 | 0 | — |
| HumanEval_117 | 25 | 1 | 7 | 0 | select_words#6 |
| HumanEval_118 | 44 | 0 | 7 | 0 | — |
| HumanEval_124 | 52 | 10 | 7 | 0 | valid_date#20, valid_date#23, valid_date#27, valid_date#28, valid_date#35, valid_date#36, valid_date#39, valid_date#40, valid_date#44, valid_date#45 |
| HumanEval_126 | 21 | 0 | 7 | 7 | — |
| HumanEval_127 | 43 | 4 | 7 | 0 | intersection#5, intersection#8, intersection#37, intersection#38 |
| HumanEval_129 | 43 | 0 | 7 | 7 | — |
| HumanEval_131 | 19 | 3 | 7 | 0 | digits#14, digits#15, digits#16 |
| HumanEval_132 | 23 | 2 | 7 | 0 | is_nested#15, is_nested#19 |
| HumanEval_134 | 18 | 0 | 7 | 0 | — |
| HumanEval_135 | 13 | 0 | 7 | 0 | — |
| HumanEval_137 | 23 | 1 | 7 | 7 | compare_one#22 |
| HumanEval_139 | 15 | 1 | 7 | 7 | special_factorial#9 |
| HumanEval_140 | 51 | 2 | 7 | 0 | fix_spaces#21, fix_spaces#22 |
| HumanEval_142 | 23 | 1 | 7 | 0 | sum_squares#15 |
| HumanEval_143 | 25 | 5 | 7 | 0 | words_in_sentence#6, words_in_sentence#7, words_in_sentence#16, words_in_sentence#17, words_in_sentence#22 |
| HumanEval_145 | 22 | 3 | 7 | 7 | order_by_points#3, order_by_points#4, order_by_points#16 |
| HumanEval_146 | 23 | 1 | 7 | 0 | specialFilter#3 |
| HumanEval_147 | 34 | 3 | 7 | 0 | get_max_triples#2, get_max_triples#5, get_max_triples#12 |
| HumanEval_148 | 41 | 1 | 7 | 0 | bf#37 |
| HumanEval_150 | 11 | 1 | 7 | 0 | x_or_y#11 |
| HumanEval_151 | 14 | 0 | 7 | 0 | — |
| HumanEval_154 | 15 | 4 | 7 | 6 | cycpattern_check#6, cycpattern_check#7, cycpattern_check#10, cycpattern_check#13 |
| HumanEval_156 | 58 | 13 | 7 | 0 | int_to_mini_roman#17, int_to_mini_roman#19, int_to_mini_roman#21, int_to_mini_roman#23, int_to_mini_roman#25, int_to_mini_roman#27, int_to_mini_roman#29, int_to_mini_roman#31, int_to_mini_roman#33, int_to_mini_roman#35, int_to_mini_roman#37, int_to_mini_roman#39, int_to_mini_roman#41 |
| HumanEval_157 | 17 | 0 | 7 | 0 | — |
| HumanEval_161 | 20 | 2 | 7 | 0 | solve#8, solve#9 |
| HumanEval_163 | 30 | 1 | 7 | 0 | generate_integers#16 |

## 5. D35 re-evaluation

| Model | Method | ok | MISMATCH | NOT_EVALUATED |
|---|---|---|---|---|
| closed | M0 | 64 | 0 | 0 |
| closed | M1 | 192 | 0 | 0 |
| closed | M2 | 192 | 0 | 0 |
| open | M0 | 20 | 0 | 0 |
| open | M1 | 59 | 0 | 1 |
| open | M2 | 60 | 0 | 0 |

- closed: cells with changed mutant outcomes: 0
- HumanEval_154__M1__open__s3: NOT_EVALUATED, stored —, re-evaluated — (mutmut status timeout)
- open: cells with changed mutant outcomes: 0

A MISMATCH with stored "—" means the run itself had no final MS for that cell.

## 6. LLM accounting

Analysed cells only. Cached = replayed from the response cache; replays count as calls and keep their original token counts.

| Model | Method | Calls | Fresh | Cached | Truncated: length | Truncated: max_tokens | Truncated: repeat_limit | Refused | Timeouts | Parse errors | Format repairs | of these parsed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| closed | M1 | 2880 | 2878 | 2 | 0 | 0 | 0 | 0 | 0 | 25 | 16 | 9 |
| closed | M2 | 2120 | 1878 | 242 | 0 | 1 | 0 | 17 | 0 | 47 | 43 | 42 |
| closed | all | 5000 | 4756 | 244 | 0 | 1 | 0 | 17 | 0 | 72 | 59 | 51 |
| open | M1 | 900 | 851 | 49 | 1 | 0 | 2 | 0 | 0 | 2 | 2 | 2 |
| open | M2 | 805 | 691 | 114 | 1 | 0 | 1 | 0 | 0 | 2 | 2 | 2 |
| open | all | 1705 | 1542 | 163 | 2 | 0 | 3 | 0 | 0 | 4 | 4 | 4 |

Parse errors: answers that did not match the schema, without truncated and refused ones. Refusals by purpose: closed kill_mutant 17; open none.

| Model | Method | Input tokens | Output tokens | Fresh input | Fresh output | Calls without token count |
|---|---|---|---|---|---|---|
| closed | M1 | 11374968 | 1797269 | 11371708 | 1795631 | 0 |
| closed | M2 | 6231897 | 1087845 | 5850048 | 948602 | 0 |
| closed | all | 17606865 | 2885114 | 17221756 | 2744233 | 0 |
| open | M1 | ≥ 1523466 | ≥ 242855 | ≥ 1450385 | ≥ 230056 | 2 |
| open | M2 | ≥ 1131616 | ≥ 164405 | ≥ 1019222 | ≥ 132095 | 1 |
| open | all | ≥ 2655082 | ≥ 407260 | ≥ 2469607 | ≥ 362151 | 3 |

≥ marks a lower bound: some calls reported no token count (D39).

Cost per killed mutant (D9), summed over cells:

| Model | Method | Killed (sum over cells) | Calls / killed | Tokens / killed | USD | USD / killed |
|---|---|---|---|---|---|---|
| closed | M1 | 4546 | 0.634 | 2897.5 | 2.0350 | 0.000448 |
| closed | M2 | 4572 | 0.464 | 1601.0 | 1.0593 | 0.000232 |
| closed | all | 9118 | 0.548 | 2247.4 | 3.0943 | 0.000339 |
| open | M1 | 1155 | 0.766 | ≥ 1506.6 | — | — |
| open | M2 | 1134 | 0.710 | ≥ 1142.9 | — | — |
| open | all | 2289 | 0.738 | ≥ 1326.4 | — | — |

USD covers fresh calls only. M2 replays M1's initial call from the cache, so its USD is lower than that of a stand-alone M2 run.

Ledger of closed_main: 4846 requests sent, 4845 completed, $3.1451 actual cost, plus $0.0028 worst case of requests without a completed line. Analysed cells: $3.0943; excluded CUTs and interrupted attempts: $0.0508. Fresh calls without a ledger cost: 0.

## 7. Do M1 and M2 share the initial suite?

| Model | CUT × seed pairs | Same model answer | Same kept suite | of these both empty | Shared for every pair |
|---|---|---|---|---|---|
| closed | 192 | 192 | 192 | 0 | yes |
| open | 60 | 60 | 60 | 0 | yes |


## 8. Figures

- `fig_ms_distribution.png`
- `fig_ms_distribution.pdf`
- `fig_ms_vs_calls.png`
- `fig_ms_vs_calls.pdf`
- `fig_paired_differences.png`
- `fig_paired_differences.pdf`
