#!/bin/bash
# flaky97.sh: the hook test, strict, 20 times on 3.12 and 10 on 3.10, each run contained, on the pinned head
Y=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt97; C=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt179m/contained.sh
P12=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt178/py/cpython-3.12.13-linux-x86_64-gnu/bin/python3.12
P10=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt178/py/cpython-3.10.20-linux-x86_64-gnu/bin/python3.10
T=GroupIdReuse.test_a_recording_hook_is_removed_only_once_its_owner_has_ended; cd $Y/base2 || exit 2
for py in $P12 $P10; do n=$([ $py = $P12 ] && echo 20 || echo 10); ok=0
  for i in $(seq 1 $n); do $C bt97-flaky env HOLDSHORT_REQUIRE_PIDNS=1 HOLDSHORT_REQUIRE_SECCOMP=1 $py tools/test_watchdog_crash.py $T < /dev/null > $Y/flaky-$(basename $py)-$i.log 2>&1 && grep -q '^OK$' $Y/flaky-$(basename $py)-$i.log && ok=$((ok+1)); done
  echo "flaky $(basename $py): $ok of $n OK"; done
