# ADR-0005 — A supervisor's death leaves no command running and the task stopped; one supervisor per task

- **Date:** 2026-12-01
- **Status:** accepted by the owner on 2026-12-01 ("Do as you suggested earlier": adopt ADR-0004's executor, decline
  the mission change for now, and design the fix for a killed watchdog). It takes effect when its pull request merges
  with `tools/test_watchdog_crash.py` passing on Linux, macOS and Windows CI.
- **Area:** `tools/host_execution.py`, the new `tools/host_keeper.py`, `tools/host_watchdog.py`, and the watchdog's
  state file (an additive change to the format ADR-0001 froze)

## Context

ADR-0004 left one acceptance case open: **the supervisor is interrupted**. Two separate gaps sat behind it, proved
by `tools/test_watchdog_crash.py`, written red first against `5e38295`:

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

1. **A keeper process on POSIX.** `host_execution` starts `tools/host_keeper.py` as the leader of a new session, and
   the keeper starts the command in that session and process group. So the group the executor already terminates on a
   timeout (its id is the keeper's pid) is unchanged. The keeper reports on a private pipe whether the command started
   (`{"pid"}` or the `OSError` that `Popen` raised, so a missing executable is still `FileNotFoundError`, exit 3), then
   waits. It exits with the command's status, or dies of the command's signal, and writes nothing to stdout or stderr.
   While the supervisor lives, a SIGTERM to the group is the supervisor's own timeout: the keeper keeps waiting for the
   command, so the SIGTERM, grace, SIGKILL sequence and the reported result are what they were.
   When the supervisor dies:
   - Linux: the kernel signals the keeper (`PR_SET_PDEATHSIG`), and the keeper, a child subreaper like the supervisor,
     kills every descendant it finds in `/proc` (a `setsid` escape included), then its own group.
   - macOS: no parent-death signal; the keeper sees its parent change within 0.1 s and kills its group. A descendant
     that left the group survives, the limit ADR-0004 already reports for a macOS timeout.
   A keeper that ends without reporting whether the command started, or does not report within the deadline (at
   least 10 s), has its whole group killed, and the run refuses with `LaunchError`.
2. **Kill on job close on Windows.** The Job Object is created with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, and the
   supervisor holds its only handle (not inheritable). When the supervisor dies, however it dies, Windows closes the
   handle and kills every process in the job. After a normal exit the limit is cleared before the handle is closed, so
   a detached background child keeps running, as before (C5). A job that cannot be given the limit is refused before
   the command is created. Windows needs no keeper.
3. **One supervisor per task.** `host_watchdog` takes an exclusive OS lock on `<state>.lock` (`flock`;
   `msvcrt.locking` on Windows) after validating its arguments and holds it until it returns. A second invocation on
   the same state exits 3, "another supervisor is running this task", and launches nothing. The operating system
   releases the lock when its holder exits, however it exits, so a lock is never stale and is never removed by hand.
   The lock file holds no data and stays beside the state.
4. **An attempt in flight is recorded.** Before it launches, the watchdog writes `in_flight: {started, pid}` to the
   state, and clears it in the same write that records the attempt's outcome. A launch that fails (nothing ran) clears
   it, or removes a state file that this invocation created. When an invocation holds the lock and finds `in_flight`,
   the supervisor that wrote it is gone: the attempt's outcome is unknown, so the task stops with the terminal reason
   `supervisor interrupted: ...` and a blocked package, and is not run again (C3). It is not recorded as a history
   record: history outcomes stay `success`, `failed` and `timeout`, as ADR-0001 froze them, and an interrupted attempt
   has no elapsed time or log to give.

## The format change (ADR-0001)

ADR-0001 froze the watchdog's state format because agent hosts read and write these files by the runbook prose. This
is an additive change, in the manner of ADR-0001's 2026-10-16 compatibility amendment:

- `in_flight` is optional. Absent means no attempt is running, so every existing state file stays valid and means
  what it meant. It is present only between the launch and the write that records the outcome, so a host only sees it
  while a supervisor runs or after one stopped mid-attempt. When present it must be exactly `{started: a finite
  nonnegative time, pid: a positive integer}`, and never beside `terminal_reason` or `repair_pending: true`; any other
  value is invalid state, preserved for reconciliation and refused (exit 3), as other invalid states are.
- `<state>.lock` is a new empty file beside the state.
- No host prose reads or writes these fields: the hosts invoke the watchdog and read its exit code and package. The
  frozen `host-hil-policy.md` still says that terminal reasons persist and refuse later launches, which remains true,
  and still assigns descendant cleanup to the host (ADR-0004, Consequences), which now under-claims more.
- An older watchdog ignores `in_flight` and would run the task again. Run one version of the tools per state.

## Evidence

`tools/test_watchdog_crash.py` (C1 to C6) runs in the stdlib gate and in the `watchdog-containment` CI job on
Linux, macOS and Windows. C6 checks that the keeper is invisible in the result: an exit status, a death by signal,
and both streams come back as the command produced them. `tools/test_host_execution_failures.py` adds F6 (POSIX: a
keeper that never reports has its whole group, command and grandchild, killed) and F7 (Windows: a job without the
kill-on-close limit is refused and the command is never created). `tools/test_host_watchdog.py` adds the invalid
`in_flight` shapes and a launch failure on a saved state.

## Consequences

- Every POSIX run starts one more Python process, the keeper, for the life of the command: about 17 MB resident, and
  about 70 ms more per run (measured on the Linux container that wrote this: `true` took 0.003 s through the old
  executor and 0.073 s through the keeper). It wakes at once when the command ends (SIGCHLD through its signal wakeup
  pipe), and every 0.1 s otherwise, to check its parent.
- A killed supervisor leaves no attempt that runs on and no task that runs twice. The interrupted task needs a fresh
  authorized task, as a timeout does.
- A Ctrl-C or a SIGTERM to the watchdog (a host's own timeout, a cancelled CI job), which killed it without cleanup,
  now ends the command tree too, and the task then stops as interrupted (checked by hand on Linux for SIGINT and
  SIGTERM; C1 tests SIGKILL, the hardest case).
- **Still open:** a command that exits normally can leave descendants running (C5 keeps this deliberately: killing
  them changes behaviour hosts rely on, and needs its own decision); process count, memory, CPU and file descriptors
  are not bounded; on macOS a descendant that left the process group survives a timeout and a supervisor's death.
- **Noticed, not changed:** a launch failure after a repair grant still consumes the grant (`repair_pending` is
  cleared before the launch, as before this ADR).

## Alternatives considered

- **Only the Linux parent-death signal on the command itself** (`preexec_fn` with `PR_SET_PDEATHSIG`). Rejected: it
  covers the direct child only, not a grandchild or a `setsid` escape, and does nothing on macOS.
- **A pid file and a liveness check instead of the lock.** Rejected: pids are reused, and two supervisors that start
  together both see no live owner. The OS lock is atomic and is released by the kernel.
- **A stale lock broken after a time limit.** Not needed: an OS lock cannot outlive its holder.
- **Recording the interrupted attempt in history as a new outcome.** Rejected for now: it changes a closed value set
  that hosts and the task-state owner read, for no decision it would change; the terminal reason carries the fact.
- **A Rust or other compiled keeper.** Not needed: the cases pass in Python on CI (ADR-0004's rule: only on evidence).
