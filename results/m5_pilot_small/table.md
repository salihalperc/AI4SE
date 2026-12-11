Pilot: 3 tasks, census CUTs with ms_m0 < 1 and n_mutants >= 10, select_seed=1 (68 candidates).

| Task | MS M0 | MS M1 | MS M2 | M1 calls | M2 calls | M1 acc / rej | M2 acc + missed / rej | M2 stop | M1 time (wall) | M2 time (wall) |
|---|---|---|---|---|---|---|---|---|---|---|
| HumanEval/64 | 20/21 = 0.952 | 20/21 = 0.952 | 20/21 = 0.952 | 15 | 10 | 7 / 13 | 5 + 0 / 4 | all_survivors_targeted | 211 s (92 s) | 407 s (364 s) |
| HumanEval/32 | 41/48 = 0.854 | 36/48 = 0.750 | 36/48 = 0.750 | 15 | 15 | 4 / 11 | 3 + 3 / 5 | budget_exhausted | 310 s (310 s) | 1270 s (1219 s) |
| HumanEval/96 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 15 | 3 | 11 / 9 | 5 + 1 / 0 | all_survivors_targeted | 303 s (303 s) | 77 s (39 s) |

time = uncached-equivalent (cache hits counted at their logged latency); (wall) = measured wall clock, where cache hits take almost no time.

Measured per cell (mean over pilot cells):

- M1: time 275 s (wall 235 s), calls 15, model latency per call 15 s, input tokens 17,565, output tokens 2,315
- M2: time 585 s (wall 540 s), calls 9, model latency per call 57 s, input tokens 10,167, output tokens 5,234

Projection, open model, 164 CUTs x 3 seeds: M1 37.5 h, M2 79.9 h, total 117.5 h (sequential). pilot tasks come from the subset MS(M0) < 1 and >= N mutants (larger functions, more survivors), so per-cell times are likely above the average over all 164 CUTs.
Projection, closed model: calls M1 7,380, M2 4,592; cost proxy M1 $1.43, M2 $1.79 (open-model token counts used as a proxy for Claude Haiku 5.5 (different tokenizer and answer lengths); prices from config.yaml; latency TBD (not measured)).
