# ADR-0005 — A supervisor's death leaves no command running and the task stopped; one supervisor per task

- **Date:** 2026-12-01
- **Status:** accepted. On 2026-12-01 the owner approved building this fix ("Do as you suggested earlier": adopt
  ADR-0004's executor, decline the mission change for now, and fix a killed watchdog with a keeper process and an
  in-flight marker). The design details below are this ADR's own, reviewed through its pull request. It takes effect
  when that pull request merges with `tools/test_watchdog_crash.py` passing on Linux, macOS and Windows CI.
- **Area:** `tools/host_execution.py`, the new `tools/host_keeper.py`, `tools/host_watchdog.py`, and the watchdog's
  state file (an additive change to the format ADR-0001 froze)

## Context

ADR-0004 left one acceptance case open: **the supervisor is interrupted**. Two separate gaps sat behind it, proved by
`tools/test_watchdog_crash.py`, written red first against `5e38295` (main at `b571add` with #162's usage-error fix):

| case | on `5e38295` |
|---|---|
| C1. the watchdog is killed hard (SIGKILL; TerminateProcess on Windows) mid-run: its command and grandchild must be dead within 10 s | fail: both kept running, with no supervisor and no deadline |
| C2. Linux: the same for a grandchild that left the process group (`setsid`) | fail |
| C3. the next invocation for the task after such a crash must not launch again | fail: the state did not show that an attempt was running, so the task ran again under the same counters |
| C4. while one supervisor runs a task, a second invocation on the same state must refuse | fail: both ran the command |
| C5. a command that exits normally still leaves a detached background child running (no new killing) | pass, and must stay so |

The executor could not see its own death: the command was a child of the watchdog, and nothing outside the watchdog
knew to end it. The state could not show an attempt in progress: the watchdog wrote the state only after the attempt
ended. Nothing stopped two watchdogs from reading the same state.

## Decision

1. **A keeper process on POSIX** (`tools/host_keeper.py`). `host_execution` starts the keeper in a session of its
   own, with two private channels: a report channel, which the keeper writes, and a control pipe, which only the
   supervisor holds open for writing. The report channel was a pipe; since ADR-0006 it is one end of a socketpair, so
   that the keeper can send pidfds: its own in its first report (`{"keeper"}`, since GPT's fifth review of #175), and
   the command's with its pid report. A line that carries descriptors says how many (`"fds"`).
   - The keeper starts the command in a new session, so the command leads its own session and process group, as it
     did when the supervisor started it directly. A signal the command sends to its own group never reaches the keeper.
   - It reports `{"pid"}`, or the `OSError` that `Popen` raised (so a missing executable is still
     `FileNotFoundError`, exit 3, nothing ran). Since ADR-0006 the pid report carries the command's pidfd where the
     system has pidfds (`SCM_RIGHTS`), opened while the command is the keeper's unreaped child. Then the keeper points
     its own stdin, stdout and stderr at `/dev/null`: only the command's tree holds the output pipes. It reports
     `{"exit"}` with the status `Popen` gives (a negative number for a signal), and stays alive. Since ADR-0006, a
     keeper that is not a subreaper (macOS) learns that status without reaping the command, so that the command's
     group id stays its own until the keeper's cleanup is done.
   - On a timeout the supervisor writes `terminate`, and the keeper runs the cleanup and reports it. The keeper is the
     child subreaper now, and its only children are the command's tree, so a supervisor's other children no longer
     make the kernel's "no child left" check impossible. Amended by ADR-0006 (#175, *Process group ids*), which
     signals a pid or a group id only while a pidfd or an unreaped process holds it:
     - Linux (verified): no process group id is signalled. Every live descendant of the keeper is signalled through a
       pidfd, its identity shown from the keeper down (its `/proc` entry names a parent already shown while both
       pidfds name unreaped processes); start times are not used. SIGTERM, the grace period, SIGKILL, and the sweep
       repeats until the kernel says the keeper has no child. A descendant that left the group now gets SIGTERM too,
       where ADR-0004 sent it only the final sweep's SIGKILL. Without pidfds, only the keeper's own children are
       signalled, by pid, and a deeper descendant once its parent's end makes it the keeper's child.
     - macOS, or Linux when the keeper cannot become a subreaper (best effort): the command's group gets SIGTERM, then
       SIGKILL, only while the keeper has not reaped the command, which keeps the group id the command's. If the keeper
       had to reap the command first (no exit watch could be set up, or it began as the command was exiting), nothing
       is signalled and the cleanup fails, saying so.
   - The supervisor writes `done` when the run is over, and the keeper exits, leaving alone whatever still runs (a
     detached background child after a normal exit, C5).
   - **When the supervisor dies**, however it dies, the kernel closes its end of the control pipe. The keeper reads end
     of file without `done` and kills, then exits. On Linux it kills every descendant it finds, each through its pidfd
     (a `setsid` escape included), until the kernel says it has no child left or 5 s pass, not stopping at an empty
     scan. On macOS it kills the command's group while it has not reaped the command (both amended by ADR-0006). This
     needs no parent-death signal, and holds at any point of the run: also after the command exited while a descendant
     still holds the output pipes (C7). On macOS a descendant that left the group survives, the limit ADR-0004 already
     reports for a macOS timeout.
   - **The command may have run** when the keeper ends, or does not answer within the deadline and one grace period,
     before it reports that the command started, or while the command runs. Then `host_execution` raises
     `OutcomeUnknown`, not an `OSError`, after killing what it can find. What the supervisor can kill itself is
     amended by ADR-0006 (GPT's second and third reviews of #175). The keeper reaps the command and may die before
     reporting it, so the supervisor signals only through the pidfd the keeper sent, and never opens one by pid:
     - Linux 6.9 or later: the pidfd's own process group (`PIDFD_SIGNAL_PROCESS_GROUP`), never a group that took its
       id;
     - an older Linux: the command alone, and the reason says that its group's other members may still run;
     - macOS: nothing, and the reason says what may still run.

     The watchdog stops the task with the terminal reason `outcome unknown: ...` (exit 2). Only an explicit
     `{"error"}` report means that nothing ran. The reason says why when it can: the keeper's own stderr before it
     started the command, or the exception it reports (`{"crash"}`) after. A keeper file that is missing or unreadable
     is found before anything starts: exit 3.
   - **The environment is the supervisor's.** The keeper runs with `-E -s`, so a `PYTHONPATH` or `PYTHONWARNINGS`
     cannot change it. Python may still set `LC_CTYPE` while the keeper starts (PEP 538 locale coercion, which `-E`
     stops `PYTHONCOERCECLOCALE=0` from turning off), so the supervisor passes its own `LC_CTYPE`, or its absence, and
     the keeper gives the command exactly that.
2. **Kill on job close on Windows.** The Job Object is created with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, and the
   supervisor holds its only handle (not inheritable). When the supervisor dies, however it dies, Windows closes the
   handle and kills every process in the job. After a normal exit the limit is cleared before the handle is closed, so
   a detached background child keeps running, as before (C5). A job that cannot be given the limit is refused before
   the command is created. Windows needs no keeper: the command is not in a process group the supervisor shares.
3. **One supervisor per task.** `host_watchdog` takes an exclusive OS lock on `<state>.lock` (`flock`;
   `msvcrt.locking` on Windows) after validating its arguments, and holds it until it returns. A second invocation on
   the same state exits 3, "another supervisor is running this task", and launches nothing. The operating system
   releases the lock when its holder exits, however it exits, so a lock is never stale and is never removed by hand.
   Windows may release a killed process's lock only after a delay, so there a busy lock is tried again for 3 s before
   it counts as another supervisor's, and a normal end unlocks explicitly. The lock file holds no data and stays beside
   the state. It is locked through a read-only descriptor, so a lock file another user created still serves.
4. **An attempt in flight is recorded.** Before it launches, the watchdog writes `in_flight: {started, pid}` to the
   state, and clears it in the same write that records the attempt's outcome. Every state write is flushed to disk
   (`fsync` of the file before its rename, and on POSIX of the directory after it), so the mark survives a lost
   machine, not only a killed process. A launch that fails (nothing ran) clears
   it, or removes a state file that this invocation created. When an invocation holds the lock and finds `in_flight`,
   the supervisor that wrote it is gone: the attempt's outcome is unknown, so the task stops with the terminal reason
   `supervisor interrupted: ...` and a blocked package, and is not run again (C3). Neither this nor `outcome unknown`
   adds a history record: history outcomes stay `success`, `failed` and `timeout`, as ADR-0001 froze them, and such an
   attempt has no elapsed time or log to give.

## The format change (ADR-0001)

ADR-0001 froze the watchdog's state format because agent hosts read and write these files by the runbook prose. This
is an additive change, in the manner of ADR-0001's 2026-10-16 compatibility amendment:

- `in_flight` is optional. Absent means no attempt is running, so every existing state file stays valid and means
  what it meant. It is present only between the launch and the write that records the outcome, so a host sees it only
  while a supervisor runs or after one stopped mid-attempt. When present it must be exactly `{started: a finite
  nonnegative time, pid: a positive integer}`, and never beside `terminal_reason` or `repair_pending: true`; any other
  value is invalid state, preserved for reconciliation and refused (exit 3), as other invalid states are.
- `<state>.lock` is a new empty file beside the state.
- No host prose reads or writes these fields: the hosts invoke the watchdog and read its exit code and package. The
  frozen `host-hil-policy.md` still says that terminal reasons persist and refuse later launches, which remains true,
  and still assigns descendant cleanup to the host (ADR-0004, Consequences), which now under-claims more.
- An older watchdog ignores `in_flight` and would run the task again. Run one version of the tools per state.

## Evidence

`tools/test_watchdog_crash.py` runs in the stdlib gate and in the `watchdog-containment` CI job on Linux, macOS and
Windows; the platform results are in the pull request. C1 to C5 are in the table above. The review of the first
version of this ADR's code found three more failures, and C6, C7 and F6 were written for them, each failing on that
version (run against it before the fix):

- C6: the keeper is invisible. The command's exit status, its death by a signal (that version reported SIGKILL as
  137), and both streams come back as the command produced them. On POSIX the command leads its own session and group
  (that version's command did not), and a command that ignores SIGINT or SIGHUP and sends it to its own group goes on
  and exits 0 (that version gave −9 and −1).
- C7: the watchdog is killed after the command exited while a descendant still holds the output pipes; the descendant
  must be dead within 10 s (that version's keeper had already exited, and the descendant ran on).
- F6 (`tools/test_host_execution_failures.py`, POSIX): a keeper that starts the command and ends without reporting
  stops the task as `outcome unknown` (exit 2), and a second invocation does not start it again (that version exited
  3 twice, "nothing ran", and started the task twice).

A second review, of the reworked code, found no race in the protocol and five smaller gaps, now closed. The tests that
can fail on that version do (run against it):
- C6's environment check: with `PYTHONCOERCECLOCALE=0` under the C locale, the command gained `LC_CTYPE=C.UTF-8`;
- F8: a keeper that fails before it reports put nothing of why in the reason;
- F9: a missing keeper file stopped the task for good as `outcome unknown` (now exit 3, nothing ran);
- `test_state_writes_reach_the_disk_before_the_command_runs`: no state write was flushed.

`test_a_lock_file_this_user_cannot_write_still_serves` checks the read-only lock; it cannot fail as root, so CI's
runners carry it. Three more close gaps in the tests rather than bugs, and pass on both versions:
- C1b: SIGTERM or SIGINT to the watchdog;
- C8: the keeper killed while the command runs (exit 2, `outcome unknown`, the command and grandchild dead). Since
  ADR-0006, on Linux before 6.9 only the command is killed and the grandchild in its group still runs; on macOS
  nothing is signalled. Either way the reason says so. From 6.9 the reason says that SIGKILL was sent to the group,
  not that every member died, which is not checked (GPT's fourth review of #175);
- C4 now holds the first command until the second invocation has returned, instead of a fixed 4 s that Windows' lock
  retry window could have overlapped.

GPT's review of the pull request found three more, now closed:
- **An OSError after the launch was taken for "nothing ran".** The watchdog clears `in_flight` and exits 3 on any
  `OSError` from `host_execution.run`. A failure after the keeper started (reading its report, closing a pipe) could
  therefore erase the mark of an attempt that may have run. Now `run` raises only `FileNotFoundError` and
  `LaunchError`, both meaning nothing ran, as `OSError`s. Every unexpected error after the keeper started (POSIX), or
  after the command was resumed (Windows), kills what can be found and becomes `OutcomeUnknown`. F10 injects an
  `OSError` after the launch: exit 2, the command dead, no second launch. It failed on the reviewed head with exit 3.
- **The six-grace-period bound.** The end of a run could take two grace periods (wait for the keeper, kill it, wait
  again), seven in all. It now takes one in all: three quarters for the keeper to exit, then its group gets SIGKILL,
  only in a way that cannot reach another group (ADR-0006, `_kill_keeper_group`). F11
  (a keeper that reports after the deadline and never answers) checks the bound. The seventh period needed a killed
  keeper that did not die, so F11 guards the bound rather than reproducing a breach.
- **Windows: kill-on-close not cleared.** When the limit cannot be cleared after a normal exit, closing the job ends
  the processes the command left running. The result now carries a `note` saying so, and the watchdog prints it. F12
  injects the failure (Windows CI).

GPT's re-review found the contract's other half open: two failures before anything runs escaped as raw `OSError`s,
not `LaunchError`. One was a Windows command that cannot be created (a `PermissionError`), the other a keeper pipe that
cannot be made on POSIX. Both are now `LaunchError`; the job handle, or the first pipe, is closed. F13 covers both. The
POSIX case failed on the re-reviewed head with a raw `OSError`; the Windows case runs on Windows CI. A watchdog test,
and F12 through the watchdog on Windows, show the note is printed.

The same review strengthened two tests. C4 now waits for the first command to say it is running, not for the state
file. A new watchdog test shows the `in_flight` write is flushed before `host_execution.run` is entered. The README no
longer assigns descendant cleanup to the host.

`tools/test_host_execution_failures.py` also has F7 (Windows: a job without the kill-on-close limit is refused, and
the command is never created); F1 now injects its fault into the keeper, and F5 expects a verified cleanup for a
supervisor with another child. `tools/test_host_watchdog.py` adds the invalid `in_flight` shapes and a launch failure
on a saved state.

## Consequences

- Every POSIX run starts one more Python process, the keeper, for the life of the run: about 17 MB resident, and
  about 55 ms more per run (measured on the Linux container that wrote this: `true` took 0.003 s through the old
  executor and a median of 0.058 s through the keeper). It wakes when a child ends (SIGCHLD through its signal wakeup
  pipe) or the control pipe has news, and once a second otherwise.
- The bound on a run's return moves from five grace periods past the deadline to six on POSIX: one more for a keeper
  whose first report comes after the deadline (`host_execution`'s docstring counts them).
- A killed supervisor leaves no attempt that runs on and no task that runs twice. The interrupted task needs a fresh
  authorized task, as a timeout does.
- A Ctrl-C or a SIGTERM to the watchdog (a host's own timeout, a cancelled CI job), which killed it without cleanup,
  now ends the command tree too, a `setsid` grandchild included, and the task then stops as interrupted (checked by
  hand on Linux for SIGINT and SIGTERM; C1 tests SIGKILL, the hardest case).
- **Still open:** a command that exits normally can leave descendants running (C5 keeps this deliberately: killing
  them changes behaviour hosts rely on, and needs its own decision); process count, memory, CPU and file descriptors
  are not bounded; on macOS a descendant that left the process group survives a timeout and a supervisor's death; if
  the keeper itself is killed while the command runs, a descendant that left the command's group may run on. Since
  ADR-0006 the command itself runs on too on macOS, and the other members of its group on Linux before 6.9; the task
  stops as `outcome unknown`, and its reason says so. On Windows the directory of the state file cannot be flushed, and
  NTFS's journal is relied on for the rename.
- **Noticed, not changed:** a launch failure after a repair grant still consumes the grant (`repair_pending` is
  cleared before the launch, as before this ADR).

## Alternatives considered

- **The keeper in the command's process group, exiting with the command** (the first version of this ADR's code).
  Rejected after its review: a command's own group signals reached the keeper, the command no longer led its group,
  and a supervisor killed after the command exited, while a descendant held the pipes, left that descendant running.
- **Only the Linux parent-death signal on the command itself** (`preexec_fn` with `PR_SET_PDEATHSIG`). Rejected: it
  covers the direct child only, not a grandchild or a `setsid` escape, and does nothing on macOS. The control pipe's
  end of file works on both.
- **A pid file and a liveness check instead of the lock.** Rejected: pids are reused, and two supervisors that start
  together both see no live owner. The OS lock is atomic and is released by the operating system.
- **Recording an interrupted attempt in history as a new outcome.** Rejected for now: it changes a closed value set
  that hosts and the task-state owner read, for no decision it would change; the terminal reason carries the fact.
- **A Rust or other compiled keeper.** Not needed: the cases pass in Python (ADR-0004's rule: only on evidence).
