#!/bin/bash
# base97.sh N: baseline run N of the full gate on the pinned head 3779ba3, in a fresh clone with its hooks, contained,
# with the gate job's env (LATIN1, ATTR_SOURCE, MERGE_TREE); its failure set and what it executed
Y=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt97; B=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt92
P12=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt178/py/cpython-3.12.13-linux-x86_64-gnu/bin/python3.12
C=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt179m/contained.sh
H=3779ba3eba03a771adcff6a1d7c30789eee36eed; n=$1
rm -rf $Y/base$n $Y/gbase$n; git clone -q /home/user/holdshort $Y/base$n && git -C $Y/base$n checkout -q --detach $H && [ "$(git -C $Y/base$n rev-parse HEAD)" = $H ] || exit 2
(cd $Y/base$n && $P12 tools/install_hooks.py > /dev/null && $P12 tools/check_hook_wiring.py > /dev/null) || { echo "hooks not wired"; exit 3; }
s=$(date +%s); $C bt97-base$n env HOLDSHORT_REQUIRE_LATIN1=1 HOLDSHORT_REQUIRE_ATTR_SOURCE=1 HOLDSHORT_REQUIRE_MERGE_TREE=1 $B/gate.sh $Y/base$n $Y/gbase$n > $Y/base$n.contain 2>&1; rc=$?
python3 -I $B/fails.py $Y/gbase$n > $Y/base$n.fails; python3 -I $B/executed.py $Y/gbase$n > $Y/base$n.executed
echo "baseline $n on ${H:0:7}: rc=$rc $(( $(date +%s) - s ))s $(tr '\n' ' ' < $Y/base$n.contain) | $(grep 'REGRESSION GATE' $Y/gbase$n/regression.log) | failures $(grep -c . $Y/base$n.fails) | executed $(wc -l < $Y/base$n.executed) | tree dirty: $(git -C $Y/base$n status --porcelain | wc -l)"
