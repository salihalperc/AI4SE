Pilot: 3 tasks, census CUTs with ms_m0 < 1 and n_mutants >= 10, select_seed=1 (68 candidates).

| Task | MS M0 | MS M1 | MS M2 | M1 calls | M2 calls | M1 acc / rej | M2 acc + missed / rej | M2 stop | M1 time (wall) | M2 time (wall) |
|---|---|---|---|---|---|---|---|---|---|---|
| HumanEval/64 | 20/21 = 0.952 | 20/21 = 0.952 | 16/21 = 0.762 | 15 | 12 | 20 / 10 | 4 + 5 / 1 | all_survivors_targeted | 261 s (261 s) | 210 s (177 s) |
| HumanEval/32 | 41/48 = 0.854 | 38/48 = 0.792 | 36/48 = 0.750 | 15 | 15 | 7 / 13 | 3 + 4 / 4 | budget_exhausted | 476 s (476 s) | 326 s (261 s) |
| HumanEval/96 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 15 | 4 | 36 / 4 | 5 + 1 / 0 | all_survivors_targeted | 881 s (881 s) | 100 s (42 s) |

time = uncached-equivalent (cache hits counted at their logged latency); (wall) = measured wall clock, where cache hits take almost no time.

Measured per cell (mean over pilot cells):

- M1: time 539 s (wall 539 s), calls 15, model latency per call 30 s, input tokens 21,737, output tokens 3,934
- M2: time 212 s (wall 160 s), calls 10, model latency per call 17 s, input tokens 11,969, output tokens 1,479

Projection, open model, 164 CUTs x 3 seeds: M1 73.7 h, M2 28.9 h, total 102.7 h (sequential). pilot tasks come from the subset MS(M0) < 1 and >= N mutants (larger functions, more survivors), so per-cell times are likely above the average over all 164 CUTs.
Projection, closed model: calls M1 7,380, M2 5,084; cost proxy M1 $2.04, M2 $0.95 (open-model token counts used as a proxy for Claude Haiku 5.5 (different tokenizer and answer lengths); prices from config.yaml; latency TBD (not measured)).
