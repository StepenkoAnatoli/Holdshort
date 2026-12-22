#!/bin/bash
# direct97.sh TREE PY PROBE...: each PROBE in the four conditions against one owner this script starts
H=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt97/hyp; TREE=$1 PY=$2; shift 2
export H_DIR=$H/tmp; rm -rf $H_DIR; mkdir -p $H_DIR; export TMPDIR=$H_DIR
sleep 600 & owner=$!
for probe in "$@"; do echo "#### $(basename $probe)"
  for mode in "as it is" "hidden" "hidden, outside the PID view"; do echo "== $mode"; "$PY" -I $H/run1.py "$TREE" "$mode" $owner $H/$probe 2>&1 | tail -4; done
  echo "== namespace"; unshare -rpf --mount-proc "$PY" -I $H/run1.py "$TREE" namespace $owner $H/$probe 2>&1 | tail -4
done
kill $owner; wait $owner 2>/dev/null
