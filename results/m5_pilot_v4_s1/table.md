Pilot: 3 tasks, census CUTs with ms_m0 < 1 and n_mutants >= 10, select_seed=1 (68 candidates).

| Task | MS M0 | MS M1 | MS M2 | MS M2 at end of targeting | M1 calls | M2 calls | M2 fallback calls | M1 acc / rej | M2 acc + missed / rej | M2 stop | M1 time (wall) | M2 time (wall) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| HumanEval/64 | 20/21 = 0.952 | 20/21 = 0.952 | 20/21 = 0.952 | 20/21 = 0.952 | 15 | 15 | 11 | 14 / 11 | 16 + 1 / 9 | all_survivors_targeted | 191 s (191 s) | 234 s (200 s) |
| HumanEval/32 | 41/48 = 0.854 | 36/48 = 0.750 | 36/48 = 0.750 | 36/48 = 0.750 | 15 | 15 | 0 | 5 / 15 | 2 + 4 / 5 | budget_exhausted | 454 s (454 s) | 389 s (324 s) |
| HumanEval/96 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 15 | 15 | 11 | 16 / 10 | 20 + 1 / 11 | all_survivors_targeted | 903 s (903 s) | 1742 s (1695 s) |

MS M2 at end of targeting = MS measured when M2 stopped targeting survivors (D27); after that, M2 fallback calls are M1-style "more" calls that use the rest of B. MS M2 = at end of budget.

time = uncached-equivalent (cache hits counted at their logged latency); (wall) = measured wall clock, where cache hits take almost no time.

Measured per cell (mean over pilot cells):

- M1: time 516 s (wall 516 s), calls 15, model latency per call 29 s, input tokens 21,952, output tokens 4,231
- M2: time 788 s (wall 739 s), calls 15, model latency per call 48 s, input tokens 23,319, output tokens 5,153

Projection, open model, 164 CUTs x 3 seeds: M1 70.5 h, M2 107.7 h, total 178.3 h (sequential). pilot tasks come from the subset MS(M0) < 1 and >= N mutants (larger functions, more survivors), so per-cell times are likely above the average over all 164 CUTs.
Projection, closed model: calls M1 7,380, M2 7,380; cost proxy M1 $2.12, M2 $2.41 (open-model token counts used as a proxy for Claude Haiku 5.5 (different tokenizer and answer lengths); prices from config.yaml; latency TBD (not measured)).
