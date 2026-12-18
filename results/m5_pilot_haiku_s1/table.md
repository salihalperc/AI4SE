Pilot: 3 tasks, census CUTs with ms_m0 < 1 and n_mutants >= 10, select_seed=1 (68 candidates).

| Task | MS M0 | MS M1 | MS M2 | MS M2 at end of targeting | M1 calls | M2 calls | M2 fallback calls | M1 acc / rej | M2 acc + missed / rej | M2 stop | M1 time (wall) | M2 time (wall) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| HumanEval/64 | 20/21 = 0.952 | 20/21 = 0.952 | 21/21 = 1.000 | 21/21 = 1.000 | 15 | 2 | 0 | 54 / 1 | 6 + 0 / 0 | no_survivors | 65 s (65 s) | 13 s (9 s) |
| HumanEval/32 | 41/48 = 0.854 | 43/48 = 0.896 | 43/48 = 0.896 | 40/48 = 0.833 | 15 | 15 | 2 | 24 / 6 | 13 + 1 / 10 | all_survivors_targeted | 65 s (65 s) | 224 s (219 s) |
| HumanEval/96 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 19/20 = 0.950 | 15 | 15 | 12 | 65 / 0 | 60 + 1 / 0 | all_survivors_targeted | 67 s (67 s) | 68 s (65 s) |

MS M2 at end of targeting = MS measured when M2 stopped targeting survivors (D27); after that, M2 fallback calls are M1-style "more" calls that use the rest of B. MS M2 = at end of budget.

time = uncached-equivalent (cache hits counted at their logged latency); (wall) = measured wall clock, where cache hits take almost no time.

Measured per cell (mean over pilot cells):

- M1: time 65 s (wall 65 s), calls 15, model latency per call 3 s, input tokens 55,803, output tokens 9,012
- M2: time 102 s (wall 98 s), calls 11, model latency per call 4 s, input tokens 31,689, output tokens 7,408

Projection, open model, 164 CUTs x 3 seeds: M1 8.9 h, M2 13.9 h, total 22.8 h (sequential). pilot tasks come from the subset MS(M0) < 1 and >= N mutants (larger functions, more survivors), so per-cell times are likely above the average over all 164 CUTs.
Projection, closed model: calls M1 7,380, M2 5,248; cost M1 $4.96, M2 $3.38 (measured claude-haiku-5-5 token counts of these pilot cells (cache replays included, as each cell counts them; the actual paid spend is in spend.jsonl); prices from config.yaml).

Spend (from spend.jsonl): 73 paid requests sent, 73 completed (255,913 input / 46,993 output tokens, $0.0491); 0 interrupted and 0 failed, counted at their worst case $0.0000; total $0.0491 of the $1.00 cap; 0 request(s) refused by the cap.
