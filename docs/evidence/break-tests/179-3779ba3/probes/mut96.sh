#!/bin/bash
# mut96.sh KIND PY: KIND applied to a fresh clone of the scratch fix, the hook test run strict there
Y=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt96; k=$1 PY=$2; T=$Y/m-$k-$(basename $PY)
rm -rf $T; git clone -q $Y/fix $T && cd $T && python3 -I $Y/cprobe96f.py tools/test_watchdog_crash.py $k >/dev/null || exit 2
"$PY" tools/install_hooks.py >/dev/null
env HOLDSHORT_REQUIRE_PIDNS=1 HOLDSHORT_REQUIRE_SECCOMP=1 /tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt179m/contained.sh m96-$k "$PY" tools/test_watchdog_crash.py GroupIdReuse.test_a_recording_hook_is_removed_only_once_its_owner_has_ended < /dev/null > $Y/m-$k-$(basename $PY).log 2>&1
echo "$k@$(basename $PY): $(grep -E '^Ran|^OK|^FAILED' $Y/m-$k-$(basename $PY).log | tr '\n' ' ')"
grep -o "hide_from_proc([^)]*): [^\"]*" $Y/m-$k-$(basename $PY).log | sort -u | cut -c1-260 | sed 's/^/    /'
rm -rf $T
