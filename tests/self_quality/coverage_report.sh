#!/bin/bash
# Branch coverage of src/mgtg from the whole test suite, run as parallel shards (M8). Needs the activated venv.
#   bash tests/self_quality/coverage_report.sh
# Writes results/self_quality/: coverage_before.txt (without the tests added in M8), coverage.txt, coverage.xml, html/,
# tests.txt (pytest's result line per shard). Exit code 1 if any shard fails.
cd "$(dirname "$0")/../.." || exit 1
OUT=results/self_quality; TMP=$(mktemp -d); mkdir -p $OUT
NEW="tests/test_core_mutants.py tests/test_budget_accounting.py"
GAP=test_modules_reached_through_attributes_are_rejected
SLOW="pilot or interrupt or ctrl_c or d27 or d32"
shard() { # name, pytest args...
  local n=$1; shift  # the log must not be named $TMP/$n.*: pytest-cov erases those files at startup
  COVERAGE_FILE=$TMP/$n python -m pytest -q --cov --cov-branch --cov-report= "$@" > "$TMP/log_$n" 2>&1
  local rc=$?; echo "$n: $(tail -1 "$TMP/log_$n")" > "$TMP/$n.res"
  [ $rc -eq 0 ] || { echo "shard $n failed:"; tail -40 "$TMP/log_$n"; touch "$TMP/failed"; }
}
shard generators_1 tests/test_generators.py -k "$SLOW" &
shard generators_2 tests/test_generators.py -k "not ($SLOW)" &
shard experiment tests/test_experiment_runner.py tests/test_experiment_selection.py tests/test_spend.py &
shard rest tests --ignore=tests/test_generators.py --ignore=tests/test_experiment_runner.py \
  --ignore=tests/test_experiment_selection.py --ignore=tests/test_spend.py \
  $(printf -- '--ignore=%s ' $NEW) -k "not $GAP" &
shard added_in_m8 $NEW tests/test_ast_filter.py -k "$GAP or test_core_mutants or test_budget_accounting" &
wait
cat "$TMP"/*.res | tee $OUT/tests.txt
[ -e "$TMP/failed" ] && exit 1
OLD="$TMP/generators_1 $TMP/generators_2 $TMP/experiment $TMP/rest"
export COVERAGE_FILE=$TMP/before
python -m coverage combine --keep -q $OLD && python -m coverage report > $OUT/coverage_before.txt
export COVERAGE_FILE=$TMP/after
python -m coverage combine --keep -q $OLD "$TMP/added_in_m8" && python -m coverage report > $OUT/coverage.txt
python -m coverage xml -q -o $OUT/coverage.xml; python -m coverage html -q -d $OUT/html
tail -1 $OUT/coverage_before.txt; tail -1 $OUT/coverage.txt
