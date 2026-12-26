#!/bin/bash
# Experiment only: off_one.sh <part|none|all> <tumbler|compare>
export PYRUNG_HOW_OFF="$1"; [ "$1" = none ] && export PYRUNG_HOW_OFF=""
export PYRUNG_HOW_COUNTS="off/$1.$2.counts"
if [ "$2" = tumbler ]; then
  timeout 1500 uv run --no-sync pytest tests/tumbler/ -q -p no:cacheprovider > "off/$1.tumbler.txt" 2>&1
else
  for i in $(seq 40); do
    timeout 1500 uv run --no-sync python -I devtools/how_compare_worker.py --tree . --out "off/$1.compare.json" > "off/$1.compare.txt" 2>&1
    code=$?; [ $code = 97 ] || [ $code = 98 ] || break
  done
  echo "exit $code after $i" >> "off/$1.compare.txt"
fi
echo "done $1 $2"
