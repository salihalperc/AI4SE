Pilot: 3 tasks, census CUTs with ms_m0 < 1 and n_mutants >= 10, select_seed=1 (68 candidates).

| Task | MS M0 | MS M1 | MS M2 | MS M2 at end of targeting | M1 calls | M2 calls | M2 fallback calls | M1 acc / rej | M2 acc + missed / rej | M2 stop | M1 time (wall) | M2 time (wall) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| HumanEval/64 | 20/21 = 0.952 | 20/21 = 0.952 | 20/21 = 0.952 | 20/21 = 0.952 | 15 | 15 | 9 | 21 / 9 | 18 + 1 / 8 | all_survivors_targeted | 381 s (381 s) | 369 s (317 s) |
| HumanEval/32 | 41/48 = 0.854 | 38/48 = 0.792 | 38/48 = 0.792 | 38/48 = 0.792 | 15 | 15 | 0 | 3 / 12 | 3 + 3 / 4 | budget_exhausted | 418 s (418 s) | 320 s (208 s) |
| HumanEval/96 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 15 | 15 | 12 | 22 / 8 | 22 + 1 / 8 | all_survivors_targeted | 501 s (501 s) | 477 s (434 s) |

MS M2 at end of targeting = MS measured when M2 stopped targeting survivors (D27); after that, M2 fallback calls are M1-style "more" calls that use the rest of B. MS M2 = at end of budget.

time = uncached-equivalent (cache hits counted at their logged latency); (wall) = measured wall clock, where cache hits take almost no time.

Measured per cell (mean over pilot cells):

- M1: time 433 s (wall 433 s), calls 15, model latency per call 25 s, input tokens 21,544, output tokens 3,093
- M2: time 389 s (wall 320 s), calls 15, model latency per call 24 s, input tokens 20,729, output tokens 2,962

Projection, open model, 164 CUTs x 3 seeds: M1 59.2 h, M2 53.1 h, total 112.4 h (sequential). pilot tasks come from the subset MS(M0) < 1 and >= N mutants (larger functions, more survivors), so per-cell times are likely above the average over all 164 CUTs.
Projection, closed model: calls M1 7,380, M2 7,380; cost proxy M1 $1.82, M2 $1.75 (open-model token counts used as a proxy for Claude Haiku 5.5 (different tokenizer and answer lengths); prices from config.yaml; latency TBD (not measured)).
