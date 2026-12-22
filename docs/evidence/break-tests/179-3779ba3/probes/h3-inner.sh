#!/bin/bash
# h3-inner.sh: inside the probe's namespace: what the file's own guard says of this /proc, then the hook test (not strict)
echo "proc entries: $(ls /proc 2>/dev/null | wc -l), pid $$"
"$PY12" -c 'import sys; sys.path[:0] = ["tools"]; import test_watchdog_crash as m; print("own_pid_view_problem:", m.own_pid_view_problem())'
exec env -u HOLDSHORT_REQUIRE_PIDNS -u HOLDSHORT_REQUIRE_SECCOMP "$PY12" tools/test_watchdog_crash.py -v GroupIdReuse.test_a_recording_hook_is_removed_only_once_its_owner_has_ended
