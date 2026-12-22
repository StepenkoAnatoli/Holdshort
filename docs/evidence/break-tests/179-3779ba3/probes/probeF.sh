#!/bin/bash
# probe.sh NAME CMD...: CMD run (from the root of a fresh clone of the pinned head, $T) in its own pids cgroup; its
# log and the unittest failure set kept as $W/probe-NAME.{log,fails}. CMD may name $T, $PY12, $PY10, $PY15, $W.
W=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt97; export T=$W/pf-$1 PY12=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt178/py/cpython-3.12.13-linux-x86_64-gnu/bin/python3.12 PY10=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt178/py/cpython-3.10.20-linux-x86_64-gnu/bin/python3.10 PY15=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt178/py/cpython-3.15-linux-x86_64-gnu/bin/python3.15 W
name=$1; shift
rm -rf $T; git clone -q /home/user/holdshort $T && git -C $T checkout -q --detach $REV 2>/dev/null || exit 2
[ "$(git -C $T rev-parse HEAD)" = "$REV" ] || exit 2
cd $T; "$PY12" tools/install_hooks.py > /dev/null && "$PY12" tools/check_hook_wiring.py > /dev/null || { echo "hooks not wired in $T"; exit 3; }; s=$(date +%s)
/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt179m/contained.sh bt95f-$name bash -c "$*" > $W/pf-$name.log 2>&1 < /dev/null; rc=$?
grep -E "^(FAIL|ERROR): " $W/pf-$name.log | sed -E 's/ \(__main__\.[^)]*\)//; s/ \(m\.[^)]*\)//' | sort > $W/pf-$name.fails
echo "pf $name@${REV:0:7} rc=$rc $(( $(date +%s) - s ))s: $(grep -E '^Ran |^OK|^FAILED' $W/pf-$name.log | tr '\n' ' ') | fails $(wc -l < $W/pf-$name.fails) | $(grep CONTAINMENT $W/pf-$name.log | tr '\n' ' ') | tree dirty: $(git -C $T status --porcelain | wc -l)"
