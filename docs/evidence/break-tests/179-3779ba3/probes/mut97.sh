#!/bin/bash
# mut97.sh KIND PY ENVMODE: KIND applied to a fresh clone of 3779ba3, the hook test run there (ENVMODE strict or nons)
Y=/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt97; k=$1 PY=$2 E=$3; T=$Y/hyp/m-$k-$E
rm -rf $T; git clone -q /home/user/holdshort $T && git -C $T checkout -q --detach 3779ba3eba03a771adcff6a1d7c30789eee36eed && cd $T && python3 -I $Y/hyp/cprobe97h.py tools/test_watchdog_crash.py $k > /dev/null || exit 2
"$PY" tools/install_hooks.py > /dev/null
if [ $E = strict ]; then ENV="HOLDSHORT_REQUIRE_PIDNS=1 HOLDSHORT_REQUIRE_SECCOMP=1"; else ENV="-u HOLDSHORT_REQUIRE_PIDNS -u HOLDSHORT_REQUIRE_SECCOMP"; fi
env $ENV /tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt179m/contained.sh m97-$k "$PY" tools/test_watchdog_crash.py -v GroupIdReuse.test_a_recording_hook_is_removed_only_once_its_owner_has_ended < /dev/null > $T.log 2>&1
echo "$k@$E: $(grep -E '^Ran|^OK|^FAILED' $T.log | tr '\n' ' ')"; grep -oE "^(FAIL|ERROR): .*|hide_from_proc\([^)]*\): [^\"\\]*" $T.log | sort -u | cut -c1-220 | sed 's/^/    /'
rm -rf $T
