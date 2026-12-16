Pilot: 3 tasks, census CUTs with ms_m0 < 1 and n_mutants >= 10, select_seed=1 (68 candidates).

| Task | MS M0 | MS M1 | MS M2 | MS M2 at end of targeting | M1 calls | M2 calls | M2 fallback calls | M1 acc / rej | M2 acc + missed / rej | M2 stop | M1 time (wall) | M2 time (wall) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| HumanEval/64 | 20/21 = 0.952 | 20/21 = 0.952 | 20/21 = 0.952 | 20/21 = 0.952 | 15 | 15 | 10 | 21 / 9 | 16 + 1 / 10 | all_survivors_targeted | 510 s (510 s) | 515 s (448 s) |
| HumanEval/32 | 41/48 = 0.854 | 39/48 = 0.812 | 36/48 = 0.750 | 36/48 = 0.750 | 15 | 15 | 0 | 9 / 11 | 4 + 2 / 6 | budget_exhausted | 474 s (474 s) | 466 s (392 s) |
| HumanEval/96 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 15 | 15 | 12 | 35 / 5 | 23 + 1 / 7 | all_survivors_targeted | 1127 s (1127 s) | 530 s (468 s) |

MS M2 at end of targeting = MS measured when M2 stopped targeting survivors (D27); after that, M2 fallback calls are M1-style "more" calls that use the rest of B. MS M2 = at end of budget.

time = uncached-equivalent (cache hits counted at their logged latency); (wall) = measured wall clock, where cache hits take almost no time.

Measured per cell (mean over pilot cells):

- M1: time 703 s (wall 703 s), calls 15, model latency per call 44 s, input tokens 23,916, output tokens 4,092
- M2: time 504 s (wall 436 s), calls 15, model latency per call 31 s, input tokens 21,195, output tokens 2,938

Projection, open model, 164 CUTs x 3 seeds: M1 96.1 h, M2 68.9 h, total 165.0 h (sequential). pilot tasks come from the subset MS(M0) < 1 and >= N mutants (larger functions, more survivors), so per-cell times are likely above the average over all 164 CUTs.
Projection, closed model: calls M1 7,380, M2 7,380; cost proxy M1 $2.18, M2 $1.77 (open-model token counts used as a proxy for Claude Haiku 5.5 (different tokenizer and answer lengths); prices from config.yaml; latency TBD (not measured)).
