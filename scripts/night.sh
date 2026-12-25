#!/bin/bash
# Unattended night run: wait for the open_main post-hoc run, then self-mutation (M8), then the M7 analysis.
#   bash scripts/night.sh
# If self-mutation fails, M7 still runs; the last line then says FAILED for that step and the exit code is 1.
set -euo pipefail
cd "$(dirname "$0")/.."

PY=.venv/bin/python
POSTHOC_CSV=results/experiment/open_main/posthoc.csv
WORK="$PWD/.selfmut_work/$(date +%Y%m%dT%H%M%S)"     # outside /tmp (survives a reboot); must be a new directory
SELFMUT_LOG=results/runs/night_selfmut.log
M7_LOG=results/runs/night_m7.log
now() { date "+%Y-%m-%d %H:%M:%S"; }

# 1. wait for the post-hoc run
echo "$(now) waiting for mgtg.experiment.posthoc to finish"
while pgrep -f "mgtg.experiment.posthoc" > /dev/null; do caffeinate -i sleep 60; done
WAIT_END=$(now)
if [ ! -f "$POSTHOC_CSV" ]; then
  echo "$WAIT_END STOP: no post-hoc process is running and $POSTHOC_CSV does not exist. The run did not finish;"
  echo "resume it with: caffeinate -i $PY -u -m mgtg.experiment.posthoc --run-name open_main"
  exit 1
fi
echo "$WAIT_END post-hoc finished"

# 2. self-mutation, "after" scores only
selfmut() {
  caffeinate -i "$PY" tests/self_quality/self_mutation.py run --work "$WORK" --label after &&
    caffeinate -i "$PY" tests/self_quality/self_mutation.py report --after "$WORK/after"
}
SELFMUT_START=$(now); SELFMUT=ok
echo "$SELFMUT_START self-mutation started (log: $SELFMUT_LOG, work: $WORK)"
selfmut > "$SELFMUT_LOG" 2>&1 || SELFMUT=FAILED
SELFMUT_END=$(now)
echo "$SELFMUT_END self-mutation $SELFMUT"

# 3. M7 analysis
M7_START=$(now); M7=ok
echo "$M7_START M7 started (log: $M7_LOG)"
PYTHONPATH=src caffeinate -i "$PY" -m mgtg.analysis.m7 > "$M7_LOG" 2>&1 || M7=FAILED
M7_END=$(now)

echo "DONE | posthoc finished $WAIT_END | self-mutation $SELFMUT $SELFMUT_START -> $SELFMUT_END | M7 $M7 $M7_START -> $M7_END"
[ "$SELFMUT" = ok ] && [ "$M7" = ok ]
